#!/usr/bin/env python3
"""Stdlib test suite for the plan review hub server (Python 3.9 or newer).

Run directly, or through `validate_skill.py --smoke`. The server is loaded from
serve.py by file path, and only its top-level names are used. The one object
touched besides functions is serve.CFG, which is only ever mutated in place.
Requests only go to 127.0.0.1. Two start-up tests have a token-protected hub
listen on all interfaces for a moment, to check the bind default.
"""
import concurrent.futures
import contextlib
import errno
import glob
import gzip
import hashlib
import html
import http.client
import importlib.util
import io
import json
import locale
import ntpath
import os
import random
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SERVE = os.path.join(HERE, "serve.py")
TOKEN = "s3cret"
GONE = "it is gone, perhaps removed in another tab"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def load_serve():
    spec = importlib.util.spec_from_file_location("plan_review_hub_serve", SERVE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


serve = load_serve()
import hubctl  # noqa: E402  (load_serve put this folder on the path)
from prh import tokens  # noqa: E402
from prh.pages import CARD  # noqa: E402

# a byte copy of prh/markdown.py at c4d3993: the renderer notes saved before #47 were
# anchored to, kept to compare with and never under test
MAIN_MARKDOWN = os.path.join(HERE, "testdata", "markdown_c4d3993.py")
MAIN_BLOB = "0a088efd480054abb5b62981ff8cb7d3af7fd049"  # its git blob id at c4d3993


def main_markdown():
    """The pinned renderer, loaded once as prh.markdown_c4d3993 (it imports prh.config)."""
    name = "prh.markdown_c4d3993"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, MAIN_MARKDOWN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not isinstance(content, str):
        content = json.dumps(content)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def open_fds():
    """How many descriptors this process has open."""
    return len(os.listdir("/dev/fd"))


def within(seconds, fn, *args):
    """fn(*args)'s result, or what it raised, from a thread given seconds to finish;
    AssertionError if it is still waiting then, as a read of a FIFO would be."""
    out = []

    def run():
        try:
            out.append((True, fn(*args)))
        except BaseException as e:
            out.append((False, e))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise AssertionError(f"{getattr(fn, '__name__', fn)} still waiting after {seconds} s")
    ok, value = out[0]
    if not ok:
        raise value
    return value


def jsonl(*records):
    return "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records)


# A log line with a byte that is not UTF-8
BAD_LINE = b'{"id": "bad", "op": "add", "srckey": "x", "text": "caf\xe9"}'
# JSON nested deeper than Python parses, and deeper than Python 3.15 can encode
DEEP_LINES = ("[" * 1000000,
              '{"id": "deep", "op": "add", "srckey": "x", "text": ' + "[" * 100000 + "]" * 100000 + "}")

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'

# Renders each input in a child process under a per-input time limit, and prints
# the ones that hang or raise. The child stops after a few, so a hang stays quick.
RENDER_CHILD = r"""
import json, signal, sys
sys.path.insert(0, sys.argv[1])
from prh import markdown
render = getattr(markdown, sys.argv[2])

class Hang(Exception):
    pass

def stop(*_):
    raise Hang()

signal.signal(signal.SIGALRM, stop)
bad = []
for text in json.load(sys.stdin):
    signal.setitimer(signal.ITIMER_REAL, 1.0)
    try:
        render(text)
    except Hang:
        bad.append(["hang", text])
    except Exception as e:
        bad.append([type(e).__name__, text])
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if len(bad) >= 5:
        break
print(json.dumps(bad))
"""


def render_in_child(cases, render="md_to_html"):
    """[[problem, input], ...] for the inputs a prh.markdown renderer hangs or fails on."""
    if not hasattr(signal, "setitimer"):
        raise unittest.SkipTest("needs signal.setitimer")
    done = subprocess.run([sys.executable, "-c", RENDER_CHILD, HERE, render], input=json.dumps(cases),
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def build_project(root):
    """A small project: a leaf plan, a two-level sub-hub, a reserved sub-hub name,
    hub assets (with a symlink escape) and one research doc."""
    write(root, "plans/alpha/plan.json", {
        "title": "Alpha plan", "docs": ["proposal.md"], "mockups": ["mockups/a.html"],
        "decisions": [{"id": "d1", "q": "Which layout?", "options": [
            {"v": "a", "label": "Layout A", "preview": "mockups/a.html"},
            {"v": "b", "label": "Layout B", "preview": "mockups/b.html"}]}],
    })
    write(root, "plans/alpha/proposal.md", "# Proposal\n\nAlpha body.\n")
    write(root, "plans/alpha/mockups/a.html", "<!doctype html><p>A</p>")
    write(root, "plans/alpha/mockups/b.html", "<!doctype html><p>B</p>")
    write(root, "plans/alpha/mockups/notes.txt", "not a mockup type")
    write(root, "plans/team/plan.json", {"title": "Team hub"})
    write(root, "plans/team/plans/leaf/plan.json",
          {"title": "Leaf plan", "mockups": ["leaf.html"]})
    write(root, "plans/team/plans/leaf/leaf.html", "<p>leaf</p>")
    write(root, "plans/team/plans/deep/plans/core/plan.json", {"title": "Core plan"})
    write(root, "plans/plan/plans/hidden/plan.json", {"title": "Hidden plan"})
    write(root, "assets/diagram.svg", SVG)
    write(root, "assets/page.html", "<p>no documents here</p>")
    write(root, "research/notes.md", "# Research notes\n\nA tagline.\n\n- finding one\n")
    outside = write(root, "outside/secret.svg", SVG)
    os.symlink(outside, os.path.join(root, "assets", "escape.svg"))


class ProjectCase(unittest.TestCase):
    """A fresh temp project and state dir, with serve.CFG pointed at it."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="prh-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.plans = os.path.join(self.root, "plans")
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.plans)
        saved = dict(serve.CFG)

        def restore():
            serve.CFG.clear()
            serve.CFG.update(saved)

        self.addCleanup(restore)
        serve.CFG.update(plansDir=self.plans, stateDir=self.state, auditsDir=None,
                         source="generic", token=None, title=None)

    def state_file(self, rel, content):
        return write(self.state, rel, content)


# ─── design system ───────────────────────────────────────────────────────────

ASSETS = os.path.join(serve.REPO, "assets")

# WCAG 2 AA: 4.5:1 for text on its surface, 3:1 for the edge of a control or a focus ring
TEXT_PAIRS = [(fg, bg) for fg, surfaces in (
    ("foreground", ("background", "card", "popover", "secondary", "muted",
                    "success-soft", "warning-soft", "destructive-soft", "info-soft")),
    ("muted-foreground", ("background", "card", "popover", "secondary", "muted")),
    ("primary-foreground", ("primary",)),
    ("background", ("foreground", "destructive")),  # tooltip, destructive button
    ("success", ("success-soft", "background", "card")),
    ("warning", ("warning-soft", "background", "card", "popover")),
    ("destructive", ("destructive-soft", "background", "card", "popover")),
    ("info", ("info-soft", "background", "card", "popover")),
) for bg in surfaces]
UI_PAIRS = [(fg, bg) for fg, surfaces in (
    ("input", ("background", "card", "popover")),     # field and filter borders, the read tick
    ("ring", ("background", "card", "popover", "muted")),
    ("primary", ("background", "card", "muted")),     # checked radio, progress bar, active tab
    ("success", ("muted",)),                           # review progress on its track
) for bg in surfaces]
# --border only separates surfaces, and --secondary only tints one; no text or control depends on them alone
# What a component draws, read from assets/hub.css: (rule, property) of a mark, of the
# surface it is seen on, and the ratio it needs. One row for each state of a control.
RENDERED = [
    # a segmented control, the theme selector among them: the selected option on the track
    ((".seg :checked+span", "background"), (".seg", "background"), 3),
    ((".seg :checked+span", "color"), (".seg :checked+span", "background"), 4.5),
    ((".seg span", "color"), (".seg", "background"), 4.5),
    # a filter: at rest, under the pointer and pressed
    ((".filter", "border"), (".filter", "background"), 3),
    ((".filter", "border"), (".filter:hover", "background"), 3),
    ((".filter", "color"), (".filter:hover", "background"), 4.5),
    ((".filter b", "color"), (".filter:hover", "background"), 4.5),
    ((".filter[aria-pressed=true]", "background"), (".filter", "background"), 3),
    ((".filter[aria-pressed=true]", "color"), (".filter[aria-pressed=true]", "background"), 4.5),
    # an outline button, at rest and under the pointer
    ((".btn-outline", "border-color"), (".btn-outline", "background"), 3),
    ((".btn-outline", "border-color"), (".btn-outline:hover", "background"), 3),
    ((".btn-outline", "color"), (".btn-outline:hover", "background"), 4.5),
    # a radio card: under the pointer and chosen
    ((".opt:hover", "border-color"), (".opt", "background"), 3),
    ((".opt:has(:checked)", "border-color"), (".opt", "background"), 3),
    # the read tick in the outline, empty and ticked
    ((".tick input", "border"), (".outline", "background"), 3),
    ((".tick :checked", "background"), (".outline", "background"), 3),
    # the chosen tab of a sheet and of the bottom bar, and both progress bars on their track
    ((".tab.on", "border-bottom-color"), (".sheet", "background"), 3),
    ((".tabbar [aria-pressed=true]", "border-top-color"), (".tabbar", "background"), 3),
    (("progress::-webkit-progress-value", "background"), ("progress", "background"), 3),
    ((".prog ::-webkit-progress-value", "background"), ("progress", "background"), 3),
    # the focus ring on the page, and the "Not answered" mark
    ((":focus-visible", "outline"), ("body", "background"), 3),
    ((".todo .q::after", "color"), (".todo .q::after", "background"), 4.5),
]
OLD_TOKENS = """bg surface surface-warm line line-2 ink-900 ink-700 ink-500 accent accent-soft accent-dark
    green green-bg yellow yellow-bg red red-bg blue blue-bg diff-removed-bg diff-removed-ink
    diff-added-bg diff-added-ink font-body font-display radius-pill""".split()


def css_blocks(name):
    """[(selector, {token: value})] for a stylesheet, comments and @media wrappers dropped."""
    text = re.sub(r"/\*.*?\*/", "", read(os.path.join(ASSETS, name)), flags=re.S)
    text = re.sub(r"@media[^{]*\{", "", text)
    return [(" ".join(sel.split()), dict(re.findall(r"--([\w-]+)\s*:\s*([^;}]+?)\s*[;}]", body + "}")))
            for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)]


def css_rules(name):
    """{selector: {property: value}} for a stylesheet. @media wrappers are dropped, so a
    small-screen rule adds to the rule it overrides."""
    text = re.sub(r"/\*.*?\*/", "", read(os.path.join(ASSETS, name)), flags=re.S)
    text = re.sub(r"@media[^{]*\{", "", text)
    rules = {}
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        declared = {prop.strip(): value.strip() for prop, _, value in
                    (line.partition(":") for line in body.split(";")) if value}
        for selector in selectors.split(","):
            rules.setdefault(" ".join(selector.split()), {}).update(declared)
    return rules


def luminance(colour):
    digits = colour.lstrip("#")
    digits = "".join(c * 2 for c in digits) if len(digits) == 3 else digits
    channels = [int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class DesignSystem(unittest.TestCase):
    def setUp(self):
        self.theme = dict(css_blocks("themes/default.css"))
        # each colour is light-dark(light, dark); other tokens serve both palettes
        root = self.theme[":root"]
        pairs = {name: re.fullmatch(r"light-dark\((#\w+),(#\w+)\)", value) for name, value in root.items()}
        self.light = {name: pair.group(1) if pair else root[name] for name, pair in pairs.items()}
        self.dark = {name: pair.group(2) for name, pair in pairs.items() if pair}

    def test_token_contrast_in_both_themes(self):
        self.assertEqual(contrast("#000", "#fff"), 21)
        self.assertAlmostEqual(contrast("#777", "#ffffff"), 4.48, places=2)
        for theme, tokens in (("light", self.light), ("dark", self.dark)):
            for pairs, needed in ((TEXT_PAIRS, 4.5), (UI_PAIRS, 3)):
                for fg, bg in pairs:
                    with self.subTest(theme=theme, fg=fg, bg=bg):
                        self.assertGreaterEqual(contrast(tokens[fg], tokens[bg]), needed)

    def test_rendered_component_states_meet_contrast(self):
        """The token pairs above say a palette can work. This reads what each component
        really draws, state by state, so a rule that picks a weak pair fails here."""
        rules = css_rules("hub.css")
        token = lambda rule, prop: re.findall(r"var\(--([\w-]+)\)", rules[rule][prop])[-1]
        for theme, tokens in (("light", self.light), ("dark", self.dark)):
            for mark, surface, needed in RENDERED:
                with self.subTest(theme=theme, mark=mark, surface=surface):
                    self.assertGreaterEqual(contrast(tokens[token(*mark)], tokens[token(*surface)]), needed)
        # the selected option is told from the others by its fill, not by a shadow or a tint
        self.assertEqual(token(".seg :checked+span", "background"), "primary")
        self.assertEqual(token(".seg", "background"), "muted")

    def test_small_screen_targets_are_44_px(self):
        css = re.sub(r"/\*.*?\*/", "", read(os.path.join(ASSETS, "hub.css")), flags=re.S)
        wide, small = css.split("@media (max-width:900px){")
        tall = [s.strip() for s in re.search(r"([^{}]+)\{min-height:44px\}", small).group(1).split(",")]
        self.assertLessEqual({".btn", ".filter", ".search", ".seg span"}, set(tall))  # Compare and Notes are .btn
        self.assertIn(".seg span", re.search(r"([^{}]+)\{min-width:44px\}", small).group(1))
        # the brand link is its 22 px mark with padding all round
        mark = re.search(r"\.brand-mark\{[^}]*width:(\d+)px;height:(\d+)px", wide).groups()
        pad = int(re.search(r"\.brand\{padding:(\d+)px\}", small).group(1))
        self.assertEqual([int(side) + 2 * pad for side in mark], [44, 44])
        # the Notes label goes, and only on a small screen; the header tightens on a phone
        self.assertRegex(small, r",#notes-label\{display:none\}")
        self.assertNotIn("#notes-label", wide)
        self.assertIn(".topbar{gap:2px;padding:0 6px}", small.split("@media (max-width:640px){")[1])
        # a long id or URL in a document, or its lead, wraps at any width (a4f3562 wrapped
        # on a phone and had a wider column); a wide table still scrolls in its own box
        self.assertIn(".anno-content,.lead{overflow-wrap:break-word}", wide)

    def test_a_long_audit_verdict_wraps_inside_its_card(self):
        # "Fixed in <64-character commit id>" has nowhere to break at a space
        rules = css_rules("hub.css")
        self.assertEqual({p: rules[".verdict"].get(p) for p in ("max-width", "white-space", "overflow-wrap")},
                         {"max-width": "100%", "white-space": "normal", "overflow-wrap": "anywhere"})
        for other in (".badge", ".chip"):
            self.assertEqual(rules[other]["white-space"], "nowrap")

    def test_a_one_line_verdict_stays_22_px_tall_at_larger_type(self):
        # its line is 1.3em; the block padding takes only the room left inside 22 px
        rules = css_rules("hub.css")
        self.assertEqual((rules[".verdict"]["min-height"], rules[".verdict"]["font"].split()[1]),
                         ("22px", "var(--text-xs)/1.3"))

        def px(value, em):  # a length of px, em, +, -, *, /, min(), max() and clamp(), in px
            value = re.sub(r"clamp\(([^,()]+),([^,()]+),([^,()]+)\)", r"max(\1,min(\2,\3))", value)
            value = re.sub(r"(-?[\d.]+)(px|em)", lambda m: f"({m[1]}*{em if m[2] == 'em' else 1})", value)
            self.assertRegex(value, r"^[\d.()*/+\- ,minax]+$")
            return eval(value, {"min": min, "max": max})

        for size in range(10, 25):
            with self.subTest(text_xs=size):
                pad = px(rules[".verdict"]["padding-block"], size)
                self.assertTrue(0 <= pad <= 2, pad)
                self.assertAlmostEqual(max(22, 1.3 * size + 2 * pad), max(22, 1.3 * size))
        self.assertEqual(px(rules[".verdict"]["padding-block"], 12), 2)  # as before at the default 12 px

    def test_every_colour_token_is_checked_and_both_dark_blocks_agree(self):
        checked = {name for pair in TEXT_PAIRS + UI_PAIRS for name in pair} | {"border", "secondary"}
        colours = {name for name, value in self.light.items() if value.startswith("#")}
        self.assertEqual(colours, checked)
        self.assertEqual(colours, {name for name, value in self.dark.items() if value.startswith("#")})
        # the system's dark and the toggle's dark are the same palette: one block defines tokens,
        # and color-scheme picks each light-dark() side
        self.assertEqual([sel for sel, tokens in css_blocks("themes/default.css") if tokens], [":root"])
        # native scrollbars and form controls follow each palette
        text = read(os.path.join(ASSETS, "themes/default.css"))
        self.assertEqual(re.findall(r"(?<![\w-])color-scheme:\s*([\w ]+?)\s*[;}]", text), ["light dark", "light", "dark"])

    def test_the_built_in_palette_is_the_theme_s_light_palette(self):
        """assets/hub.css stands alone: with no theme, or one written for an earlier
        version, every token it uses still has a value."""
        blocks = css_blocks("hub.css")
        built_in = dict(blocks)["html"]
        for name, value in self.light.items():
            if value.startswith("#"):
                with self.subTest(token=name):
                    self.assertEqual(re.findall(r"#[0-9a-f]{3,6}", built_in[name])[-1], value)
        css = read(os.path.join(ASSETS, "hub.css"))
        used = set(re.findall(r"var\(--([\w-]+)", css.split("/* ── base ── */")[1]))
        self.assertEqual(used - set(built_in), {"theme-toggle"})  # set only by a theme with a dark palette
        # an earlier version's theme: its names are read by the built-in palette...
        old_names = set(re.findall(r"var\(--([\w-]+)", css.split("/* ── base ── */")[0]))
        self.assertLessEqual(old_names, set(OLD_TOKENS))
        self.assertGreaterEqual(old_names, {"bg", "surface", "ink-900", "ink-700", "accent", "line",
                                            "green", "yellow", "red", "blue", "font-body"})
        # ...and the default theme still defines every one of them, for plan content
        aliases = [tokens for sel, tokens in css_blocks("themes/default.css") if sel == ":root"][-1]
        self.assertLessEqual(set(OLD_TOKENS), set(aliases))
        # an alias must not point back at a token that reads it (a cycle makes both invalid)
        for name in old_names:
            target = re.fullmatch(r"var\(--([\w-]+)\)", aliases[name]).group(1)
            self.assertTrue(target in self.light or target in aliases, name)

    def test_css_and_js_stay_within_their_budget(self):
        sizes = {name: os.path.getsize(os.path.join(ASSETS, name))
                 for name in ("hub.css", "hub.js", "themes/default.css")}
        self.assertLessEqual(sum(sizes.values()), 51642, sizes)
        # the outbox and drafts: its own file, on the pages that save, with its own cap. #85 raised it from 16,000:
        # a form that Chromium puts back over the draft waits for a choice
        self.assertLessEqual(os.path.getsize(os.path.join(ASSETS, "sync.js")), 16900)
        # review pages alone load review.css and review.js (test_review_page checks the links)
        review = {name: os.path.getsize(os.path.join(ASSETS, name)) for name in ("review.css", "review.js")}
        self.assertLessEqual(sum(review.values()), 10000, review)
        # a page with a frontmatter card alone loads card.css (FrontmatterCard checks the link)
        self.assertLessEqual(os.path.getsize(os.path.join(ASSETS, "card.css")), 600)
        # #86 raised anchors.js from 16,500 and anno-anchors.js from 6,500: notes saved before
        # GFM table cells are read in main's cells
        for asset, cap in (("anchors.js", 17500), ("anno-anchors.js", 7600), ("cite-chips.js", 8000), ("cite-editor.js", 9000), ("cite-link.js", 3500), ("cite.css", 3000)):
            self.assertLessEqual(os.path.getsize(os.path.join(ASSETS, asset)), cap, asset)
        self.assertEqual(sorted(os.listdir(ASSETS)),
                         ["anchors.js", "anno-anchors.js", "card.css", "cite-chips.js", "cite-editor.js", "cite-link.js", "cite.css", "hub.css", "hub.js",
                          "review.css", "review.js", "sync.js", "themes"])

    def test_cite_assets_use_text_and_keep_span_selectors_separate(self):
        for name in ("anchors.js", "anno-anchors.js", "cite-editor.js", "cite-chips.js", "cite-link.js"):
            text = read(os.path.join(ASSETS, name))
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                           "localStorage", "sessionStorage"):
                self.assertNotIn(banned, text, (name, banned))
            if name != "cite-link.js":
                self.assertNotIn("navigator.clipboard", text, name)
        css = read(os.path.join(ASSETS, "cite.css"))
        for selector in re.findall(r"([^{}]+)\{", css):
            if "::highlight(" in selector:
                self.assertTrue(all("::highlight(" in part for part in selector.split(",")), selector)

    def test_the_theme_is_applied_before_the_first_paint(self):
        page = serve.render_index([], "")
        head = page.split("</head>")[0]
        scripts = re.findall(r"<script>.*?</script>", head, flags=re.S)
        self.assertEqual(len(scripts), 1)
        self.assertLess(len(scripts[0]), 400)
        self.assertLess(head.index(scripts[0]), head.index("<style>"))
        self.assertIn('localStorage.getItem("prh-theme")', scripts[0])
        self.assertIn("try{", scripts[0])
        # earlier builds' outbox keys start "prh:"; nothing reads or writes them
        for source in (scripts[0], read(os.path.join(ASSETS, "hub.js"))):
            self.assertNotIn("prh:", source)
        self.assertEqual(sorted(re.findall(r"[\"'](prh-[\w-]+)", read(os.path.join(ASSETS, "hub.js")))),
                         ["prh-read-", "prh-reload", "prh-theme", "prh-theme"])

    def test_the_page_script_keeps_to_plain_http_and_text(self):
        for name, least in (("hub.js", 400), ("sync.js", 150)):
            script = re.sub(r"/\*.*?\*/", "", read(os.path.join(ASSETS, name)), flags=re.S)
            lines = [line for line in script.splitlines() if not line.lstrip().startswith("//")]
            self.assertGreater(len(lines), least, name)
            # dynamic text is set as text; the hub is plain http, so no secure-context APIs
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "randomUUID",
                           "navigator.clipboard", "navigator.locks", "crypto.subtle"):
                with self.subTest(name=name, banned=banned):
                    self.assertNotIn(banned, "\n".join(lines))
            # storage can be blocked, so every use of it is inside a try block
            uses = [i for i, line in enumerate(lines) if "localStorage" in line or "sessionStorage" in line]
            self.assertGreaterEqual(len(uses), 5, name)
            for i in uses:
                self.assertTrue(any("try {" in line for line in lines[max(0, i - 3):i + 1]), lines[i])

    def test_the_outbox_keeps_to_its_own_tab_and_its_own_keys(self):
        script = read(os.path.join(ASSETS, "sync.js"))
        # per tab: nothing shared between tabs, and no key of an earlier build is read
        for shared in ("localStorage", "BroadcastChannel", "addEventListener('storage'", "indexedDB"):
            self.assertNotIn(shared, script)
        self.assertEqual(re.findall(r"'prh[^']*'", script), ["'prh:'"])
        self.assertIn("const K = 'prh:' + HUB + ':2:'", script)

    def test_a_missing_theme_file_falls_back_to_the_built_in_palette(self):
        with mock.patch.dict(serve.CFG, themePath=os.path.join(ASSETS, "themes", "nope.css")):
            self.assertEqual(sys.modules[serve.HubHandler.__module__].load_theme_css(), "")


# ─── markdown ────────────────────────────────────────────────────────────────

class MarkdownGoldens(ProjectCase):
    def check(self, source, expected):
        self.assertEqual(serve.md_to_html(source), expected)

    def test_the_pinned_main_renderer_is_c4d3993s(self):
        with open(MAIN_MARKDOWN, "rb") as f:
            data = f.read()
        self.assertEqual(hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(), MAIN_BLOB)
        self.assertEqual(main_markdown().md_to_html("- a\n  - b"), "<ul class='md-ul'>\n<li>a</li>\n<li>b</li>\n</ul>")

    def test_headings(self):
        self.check("# One\n## Two\n### Three\n#### Four\n##### Five", "\n".join([
            "<h3 class='md-h'>One</h3>", "<h4 class='md-h'>Two</h4>",
            "<h5 class='md-h'>Three</h5>", "<h6 class='md-h'>Four</h6>",
            "<p>##### Five</p>"]))

    def test_paragraphs_reflow_and_rules(self):
        self.check("soft\nwrapped **bold** *italic* `code`\n\n---\nnext",
                   "<p>soft wrapped <strong>bold</strong> <em>italic</em> <code>code</code></p>\n"
                   "<hr class='md-hr'>\n<p>next</p>")

    def test_nested_and_wrapped_lists(self):
        # an item indented 2 or more past the item above opens a list inside it (#47); between two
        # items' text stand as many newlines as main's flat lists had, so notes keep their text
        self.check("- first item\n  wraps here\n  - nested\n- last\n\n1. one\n   wraps\n2. two",
                   "<ul class='md-ul'>\n<li>first item wraps here<ul class='md-ul'>\n<li>nested</li></ul></li>\n"
                   "<li>last</li>\n</ul>\n<ol class='md-ol'>\n<li>one wraps</li>\n<li>two</li>\n</ol>")
        # bullets and numbers mix at any level, one tab reaches the next multiple of 4, any white
        # space indents (NBSP too), and a line that opens no block is the item's, as on main
        self.check(">\t- a\n>\t\t- b\n> \t1. c",
                   "<blockquote class='md-quote'><ul class='md-ul'>\n<li>a<ul class='md-ul'>\n<li>b</li>\n</ul>\n"
                   "<ol class='md-ol'>\n<li>c</li></ol></li>\n</ul></blockquote>")
        self.check("- a\n\xa0\xa0- b", "<ul class='md-ul'>\n<li>a<ul class='md-ul'>\n<li>b</li></ul></li>\n</ul>")
        self.check("- a\nlazy\n  - b\n  more\n- c", "<ul class='md-ul'>\n<li>a lazy<ul class='md-ul'>\n"
                   "<li>b more</li></ul></li>\n<li>c</li>\n</ul>")
        # escaped HTML and composed inline markup stay main's, item by item
        self.check("- <b>x</b> &amp;\n  - [*`**x**`*](https://example.com) and [*a **`![x](/i.png)`** b*](u)",
                   "<ul class='md-ul'>\n<li>&lt;b&gt;x&lt;/b&gt; &amp;amp;<ul class='md-ul'>\n<li><a href="
                   '"https://example.com" target="_blank" rel="noopener"><em><code><strong>x</strong></code></em></a> '
                   'and <a href="u"><em>a <strong><code><img class="md-img" src="/i.png" alt="x" loading="lazy">'
                   "</code></strong> b</em></a></li></ul></li>\n</ul>")

    def test_an_ordered_list_keeps_its_first_number_while_it_ends_by_99(self):
        self.check("98. a\n99. b", "<ol class='md-ol' start='98'>\n<li>a</li>\n<li>b</li>\n</ol>")
        self.check("- x\n  98. a\n  99. b", "<ul class='md-ul'>\n<li>x\n\n<ol class='md-ol' start='98'>\n<li>a</li>\n"
                   "<li>b</li></ol></li>\n</ul>")
        # past 99 it counts from 1, as main does
        self.check("99. a\n100. b", main_markdown().md_to_html("99. a\n100. b"))
        self.check("- x\n  98. a\n  99. b\n  100. c", "<ul class='md-ul'>\n<li>x\n\n<ol class='md-ol'>\n<li>a</li>\n"
                   "<li>b</li>\n<li>c</li></ol></li>\n</ul>")
        # digits of any script, with zeros of any script dropped; a long number is past 99
        self.check("- x\n  \u06600\uff17. seven\n  8. eight", "<ul class='md-ul'>\n<li>x\n\n"
                   "<ol class='md-ol' start='7'>\n<li>seven</li>\n<li>eight</li></ol></li>\n</ul>")
        for number in ("9" * 5000, "0" * 5000 + "1"):
            with self.subTest(number=number[:3]):
                self.check(number + ". a\n2. b", main_markdown().md_to_html(number + ". a\n2. b"))
        # lists of both kinds side by side are one run, with one decision
        self.check("1. a\n- b\n\u0667. c", "<ol class='md-ol'>\n<li>a</li>\n</ol>\n<ul class='md-ul'>\n<li>b</li>\n"
                   "</ul>\n<ol class='md-ol' start='7'>\n<li>c</li>\n</ol>")

    def test_regrouping_never_makes_a_marker_past_99(self):
        # main draws one one-item list for each "1. top"; nested, they would be one list
        main = main_markdown().md_to_html
        self.check("1. top\n  - child\n" * 100, main("1. top\n  - child\n" * 100))
        self.check("1. top\n  - child\n" * 1000, main("1. top\n  - child\n" * 1000))
        nested = serve.md_to_html("1. top\n  - child\n" * 99)
        self.assertEqual((nested.count("<ol"), nested.count("<li>top"), nested.count("start")), (1, 99, 0))

    def test_a_run_nests_while_quotes_and_levels_come_to_at_most_8(self):
        main, q = main_markdown().md_to_html, lambda n, text: "\n".join("> " * n + line for line in text.splitlines())
        stairs = lambda levels: "\n".join("  " * k + "- step %d" % k for k in range(levels))  # noqa: E731
        nested = serve.md_to_html(stairs(8))
        self.assertEqual((nested.count("<ul"), nested.count("</li></ul>")), (8, 7))
        for source in (stairs(9), q(1, stairs(8)), q(14, stairs(8)), q(7, "- a\n  1. b"), q(8, "3. x\n4. y"),
                       q(9, "3. x\n4. y"), q(8, "- a\n  - b")):
            with self.subTest(source=source):
                self.check(source, main(source))
        # under 7 quotes a flat run keeps a safe start
        self.check(q(7, "3. x\n4. y"), "<blockquote class='md-quote'>" * 7 + "<ol class='md-ol' start='3'>\n<li>x</li>\n"
                   "<li>y</li>\n</ol>" + "</blockquote>" * 7)
        self.check(q(6, "- a\n  1. b"), "<blockquote class='md-quote'>" * 6 + "<ul class='md-ul'>\n<li>a\n\n"
                   "<ol class='md-ol'>\n<li>b</li></ol></li>\n</ul>" + "</blockquote>" * 6)

    def test_an_inline_svg_line_joins_an_item_only_as_main_s_continuation(self):
        write(self.root, "assets/deep.svg", SVG)
        figure = ("<figure class='md-svg'><svg viewBox=\"0 0 10 10\" xmlns=\"http://www.w3.org/2000/svg\">"
                  "<rect width=\"10\" height=\"10\" /></svg></figure>")
        # straight after an item, main reads the line as the item's: an <img> in its text
        self.check("- a\n![alt](/hub-assets/deep.svg?inline)\n  \u0667. b",
                   "<ul class='md-ul'>\n<li>a <img class=\"md-img\" src=\"/hub-assets/deep.svg?inline\" alt=\"alt\" "
                   "loading=\"lazy\">\n\n<ol class='md-ol' start='7'>\n<li>b</li></ol></li>\n</ul>")
        # after a blank line, the figure stands outside any run, in a quote as out of one
        self.check("- a\n  - b\n\n![alt](/hub-assets/deep.svg?inline)\n\n  - c",
                   "<ul class='md-ul'>\n<li>a<ul class='md-ul'>\n<li>b</li></ul></li>\n</ul>\n" + figure
                   + "\n<ul class='md-ul'>\n<li>c</li>\n</ul>")
        self.check("> - a\n>   - b\n>\n> ![alt](/hub-assets/deep.svg?inline)",
                   "<blockquote class='md-quote'><ul class='md-ul'>\n<li>a<ul class='md-ul'>\n<li>b</li></ul></li>\n"
                   "</ul>\n" + figure + "</blockquote>")

    def test_checkboxes(self):
        self.check("- [ ] open\n- [x] done\n- [X] also", "\n".join([
            "<ul class='md-ul'>",
            "<li><span class='chk'>&#9744;</span> open</li>",
            "<li><span class='chk chk-done'>&#9745;</span> done</li>",
            "<li><span class='chk chk-done'>&#9745;</span> also</li>",
            "</ul>"]))

    def test_table(self):
        self.check("| A | B |\n|---|:--|\n| 1 | **2** |\n| <x> | |",
                   "<table class='md-table'><thead><tr><th>A</th><th>B</th></tr></thead><tbody>"
                   "<tr><td>1</td><td><strong>2</strong></td></tr>"
                   "<tr><td>&lt;x&gt;</td><td></td></tr></tbody></table>")

    def test_table_cells_are_gfm(self):
        shown = lambda source: re.sub(r"<template data-v1>.*?</template>", "", serve.md_to_html(source))
        # \| is a pipe in the cell, in code spans too; a pipe with no backslash splits
        self.assertEqual(shown("| A\\|B | C |\n|---|---|\n| \"open\" \\| \"done\" | `a\\|b` |\n| x | y \\||\n| z \\|"),
                         "<table class='md-table'><thead><tr><th>A|B</th><th>C</th></tr></thead><tbody>"
                         "<tr><td>&quot;open&quot; | &quot;done&quot;</td><td><code>a|b</code></td></tr>"
                         "<tr><td>x</td><td>y |</td></tr><tr><td>z |</td></tr></tbody></table>")
        # one pipe opens a row and one closes it: the cells between stay under their own headings
        self.assertEqual(shown("| A | B | C |\n|---|---|---|\n||x\\|y|z|\n| x | y ||"),
                         "<table class='md-table'><thead><tr><th>A</th><th>B</th><th>C</th></tr></thead><tbody>"
                         "<tr><td></td><td>x|y</td><td>z</td></tr><tr><td>x</td><td>y</td><td></td></tr></tbody></table>")

    def test_a_row_whose_text_changed_keeps_mains_cells_for_v1_anchors(self):
        # #86: notes saved before were found in the text of main's cells. A row whose words
        # differ now carries main's cells in a template; putting them back gives main's page.
        main = main_markdown().md_to_html
        restore = lambda page: re.sub(r"<tr>(?:(?!</tr>).)*<template data-v1>(.*?)</template></tr>", r"<tr>\1</tr>", page)
        for source in (
            "|Env|Action|\n|---|---|\n|Prod| changes \\| hold \\| until |\n|Test| changes \\ [hold](a\\|b) \\ until |",
            "| A\\|B | C |\n|---|---|\n| \"open\" \\| \"done\" | `a\\|b` |\n| x | y \\||\n| z \\|",
            "| A | B |\n|---|---|\n| **a \\| b** | <x> \\| & |\n| plain | row |",
            "> | A | B |\n> |---|---|\n> | a \\| b | c |",
        ):
            with self.subTest(source=source):
                page = serve.md_to_html(source)
                self.assertIn("<template data-v1>", page)
                self.assertEqual(restore(page), main(source))
        # an empty first or last cell adds no words, so the row keeps no copy
        for source in ("| A | B | C |\n|---|---|---|\n|| x | y |\n| x | y ||", "| A | B |\n|---|---|\n| 1 | **2** |"):
            with self.subTest(source=source):
                self.assertNotIn("data-v1", serve.md_to_html(source))

    def test_blockquote_nests_blocks(self):
        self.check("> quoted\n> prose\n>\n> - item",
                   "<blockquote class='md-quote'><p>quoted prose</p>\n"
                   "<ul class='md-ul'>\n<li>item</li>\n</ul></blockquote>")

    def test_fenced_code_is_verbatim_and_escaped(self):
        self.check("```py\n<b> **x**\n  - y\n```\nafter",
                   "<pre class='code-block'><code>&lt;b&gt; **x**\n  - y</code></pre>\n<p>after</p>")

    def test_diff_fences_are_marked_for_hub_js_to_colour(self):
        self.check("```diff\n@@ -1 +1 @@\n-old\n+new\n same\n```\nafter",
                   "<pre class='code-block diff'><code>@@ -1 +1 @@\n-old\n+new\n same</code></pre>\n<p>after</p>")
        # indented under a list item, the text stays as written and hub.js is told how far in it is
        self.check("  ``` Diff x\n  +a\n   b\n+c\n  ```",
                   "<pre class='code-block diff' data-pad='2'><code>  +a\n   b\n+c</code></pre>")
        for info in ("", "py", "diffx", "patch"):
            with self.subTest(info=info):
                self.check(f"  ```{info}\n  +a\n  ```", "<pre class='code-block'><code>  +a</code></pre>")

    def test_a_diffs_hunk_counts_tell_changes_from_file_names(self):
        def names(*rows, pad=""):
            out = serve.md_to_html("\n".join(pad + row for row in ("```diff", *rows, "```")))
            return (re.findall(r"data-names='([^']*)'", out) or [""])[0]
        head = ("diff --git a/x b/x", "--- a/x", "+++ b/x")
        for pad in ("", "  "):
            with self.subTest(pad=pad):
                # the deletion "-- sample" and addition "++ sample" end a hunk, before the next
                self.assertEqual(names(*head, "@@ -1,2 +1,2 @@", " same", "--- sample", "+++ sample", "@@ -9 +9 @@",
                                       "--- sql", "+++ x", *head, pad=pad), "1 2 11 12")
        # no counts: all of it, to the next "@@" or "diff " line
        self.assertEqual(names("@@", "--- a", "+++ b", " c", *head), "5 6")
        # a count of 0, and a "\\" line that is none of the hunk's
        self.assertEqual(names("@@ -0,0 +1,2 @@", "+++ one", "+++ two", "+++ b/y"), "3")
        self.assertEqual(names("@@ -1 +1 @@", "--- a", "\\ No newline at end of file", "+++ b"), "")
        # a blank line is a context line, and lines before any hunk can name files
        self.assertEqual(names("@@ -2 +2 @@", "", "--- a/y"), "2")
        self.assertEqual(names("--- a", "+++ b", "-old", "+new"), "0 1")
        self.assertEqual(names(f"@@ -1,{'9' * 5000} +1 @@", "--- a"), "")

    def test_a_hunk_header_gives_counts_only_when_it_is_closed(self):
        def names(header):
            out = serve.md_to_html(f"```diff\n{header}\n--- a\n+++ b\n--- c\n```")
            return (re.findall(r"data-names='([^']*)'", out) or [""])[0]
        self.assertEqual(names("@@ -1 +1 @@"), "3")  # one line each way, then "--- c" names a file
        self.assertEqual(names("@@ -1,1 +1,1 @@ def f():"), "3")
        for header in ("@@ -1 +1", "@@ -1 +1 @", "@@ -1,1 +1,1"):
            with self.subTest(header=header):
                self.assertEqual(names(header), "")  # no ranges, so the hunk is open-ended

    def test_a_note_saved_before_still_finds_its_text_in_a_diff_fence(self):
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "- item\n\n  ```diff\n  -prior\n  +after\n  ```\n")
        plans = serve.load_plans()
        page = serve.render_plan(plans[0], plans, "")
        body = page.split("<div class='anno-content'", 1)[1].split(">", 1)[1].split("<footer", 1)[0]
        text = html.unescape(re.sub(r"<[^>]*>", "", body))
        # offsets as a hub from before diff fences were coloured (d105498) saved them
        note = {"gstart": 8, "gend": 25, "selection": "  -prior\n  +after"}
        self.assertEqual(text[note["gstart"]:note["gend"]], note["selection"])

    def test_hostile_diff_lines_are_only_ever_text(self):
        rows = ["+</code></pre><script>alert(1)</script>", "-<img src=x onerror=alert(1)>",
                "@@ \"'> [x](javascript:alert(1)) @@"]
        self.check("```diff\n" + "\n".join(rows) + "\n```",
                   f"<pre class='code-block diff'><code>{html.escape(chr(10).join(rows))}</code></pre>")
        # and hub.js builds the coloured rows from that text, never from markup
        self.assertNotIn("innerHTML", read(os.path.join(HERE, "..", "assets", "hub.js")))

    def test_links(self):
        self.check("[rel](docs/a.md) [ext](https://example.com/a)",
                   '<p><a href="docs/a.md">rel</a> '
                   '<a href="https://example.com/a" target="_blank" rel="noopener">ext</a></p>')
        self.assertEqual(serve.inline_md("[text](https://example.com)", links=False), "text")

    def test_inline_links_with_long_open_label_runs(self):
        label = "[x" * 2000
        malformed = label + "]! "
        image = "!" + label + "](/image.png)"
        img = f'<img class="md-img" src="/image.png" alt="{label[1:]}" loading="lazy">'
        for source, with_links, without_links in (
                (label, label, label),
                ("!" + label, "!" + label, "!" + label),
                (malformed + "[ok](/next)", malformed + '<a href="/next">ok</a>', malformed + "ok"),
                (label + "](/next)", f'<a href="/next">{label[1:]}</a>', label[1:]),
                (image, img, img),
                (label + "**x**](java\tscript:x)", label + "**x**](java\tscript:x)",
                 label + "**x**](java\tscript:x)")):
            with self.subTest(tail=source[-32:]):
                self.assertEqual(serve.inline_md(source), with_links)
                self.assertEqual(serve.inline_md(source, links=False), without_links)

    def test_unfinished_links_take_linear_time(self):
        def fastest(source, links):
            times = []
            for _ in range(3):
                start = time.process_time_ns()
                serve.inline_md(source, links=links)
                times.append(time.process_time_ns() - start)
            return min(times)

        for part, links in (("[x", True), ("[x](", True), ("[x](https://", True),
                            ("![x](", True), ("[x](", False)):
            with self.subTest(part=part, links=links):
                small = part * (8000 if part == "[x" else 500)
                # Four times the text takes about 16 times as long if each opener retries to the end.
                self.assertLess(fastest(small * 4, links), 9 * fastest(small, links))

    def test_inline_link_matching_against_pinned_renderer(self):
        baseline = main_markdown().inline_md
        rng = random.Random(87)
        fragments = ["[", "![", "]", "[x", "](", ")", "()", "[x](", "[**x**](/ok)",
                     "[x](https://example.invalid)", "[x](http://)", "[x](javascript:x)",
                     "![]()", "![](/i.png)", "![x](relative.png)", "[![i](/i.png)](data:x)",
                     "**", "*", "`", "\0", "\n", "<x>", "é", "'", '"']
        cases = ["".join(rng.choices(fragments, k=rng.randint(1, 20))) for _ in range(5000)]
        cases += ["[x]([y](/z))", "[[x]()](#ok)", "[x](http://[y](/ok)",
                  "[x](prefix![i](/i.png)[y](/ok)", "[x](prefix![i](/i.png))",
                  "[x]([y]([before ![i](/i.png) after](/ok)", "[]([x]([y](https://a.test)"]
        for source in cases:
            for links in (True, False):
                self.assertEqual(serve.inline_md(source, links=links), baseline(source, links=links),
                                 (source, links))

    def test_allowed_link_schemes(self):
        for source, expected in (
                ("[**a**](https://x.test/a)", '<a href="https://x.test/a" target="_blank" rel="noopener"><strong>a</strong></a>'),
                ("[a](HTTP://x.test)", '<a href="HTTP://x.test">a</a>'),
                ("[a](mailto:me@x.test)", '<a href="mailto:me@x.test">a</a>'),
                ("[a](docs/a.md)", '<a href="docs/a.md">a</a>'),
                ("[a](/plan/x)", '<a href="/plan/x">a</a>'),
                ("[a](#section)", '<a href="#section">a</a>'),
                ("[a](notes.md#part:two)", '<a href="notes.md#part:two">a</a>')):
            with self.subTest(source=source):
                self.check(source, f"<p>{expected}</p>")

    def test_other_link_and_image_schemes_stay_text(self):
        # the whole construct stays literal: no link, and no markup in its label
        for url in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "java\tscript:alert(1)",
                    " javascript:alert(1)", "java\x01script:alert(1)", "data:text/html,<b>x</b>",
                    "vbscript:msgbox(1)", "file:///etc/passwd", "ftp://x.test/a"):
            for source in (f"[**bold** *it*]({url})", f"![alt]({url})", f"[![i](/hub-assets/a.png)]({url})"):
                with self.subTest(source=source):
                    self.check(f"see {source} end", f"<p>see {html.escape(source)} end</p>")
        self.assertEqual(serve.inline_md("[a](javascript:x)", links=False), "[a](javascript:x)")
        self.check("[a](https://x.test) [b](javascript:x)",
                   '<p><a href="https://x.test" target="_blank" rel="noopener">a</a> [b](javascript:x)</p>')

    def test_a_pipe_row_with_no_table_never_hangs(self):
        # a lone "| text |" once kept the renderer looping on the same line
        cases = ["| plain text |", "| leading only", "trailing only |", "| one |\n| two |",
                 "> | quoted |", "intro\n| row |\nafter"]
        self.assertEqual(render_in_child(cases), [])
        self.check("| one |\n| two |\nnext", "<p>| one |</p>\n<p>| two | next</p>")

    def test_fuzzed_markdown_always_renders(self):
        rng = random.Random(20261206)
        pieces = list("|-*_#>`[]()!:\\ \t\n1.xa/") + [
            "```", "- ", "1. ", "| ", " |", "\n\n", "**", "![", "](", "https://", "javascript:",
            "[ ]", "[x]", "---", "|---|", "> ", "#### ", "/hub-assets/a.svg"]
        cases = ["".join(rng.choice(pieces) for _ in range(rng.randint(1, 16))) for _ in range(4000)]
        self.assertEqual(render_in_child(cases), [])

    def test_a_link_is_never_read_out_of_an_emitted_anchor(self):
        # the relative-link pass once scanned the anchors the absolute pass had made,
        # and matched from inside one's label into the text after it
        for url in ("javascript:alert%281%29", "JaVaScRiPt:x", "data:text/html,x", "vbscript:x"):
            source = f"[x [y](https://a.test)]({url})"
            with self.subTest(url=url):
                self.check(source, '<p><a href="https://a.test" target="_blank" rel="noopener">x [y</a>'
                                   f"]({html.escape(url)})</p>")

    def test_fuzzed_links_only_ever_point_at_allowed_schemes(self):
        rng = random.Random(20261207)
        pieces = ["[", "]", "(", ")", "![", "](", ")](", "[x [y](", "https://a.test", "http://b.test",
                  "mailto:m@x.test", "javascript:", "JaVaScRiPt:", "java\tscript:", " javascript:",
                  "\x01javascript:", "data:", "data:image/", "vbscript:", "file:", "x", "/", "#",
                  "*", "**", "`", ":", "%28", "&", '"', "'", "<", ">", " ", "\n", "/hub-assets/a.png"]
        allowed = {"href": ("http", "https", "mailto"), "src": ("http", "https", "data")}
        for _ in range(6000):
            source = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 24)))
            for out in (serve.md_to_html(source), serve.inline_md(source)):
                for attr, value in re.findall(r'\b(href|src)="([^"]*)"', out):
                    # as a browser reads it: entities decoded, and the scheme with no
                    # whitespace or control characters and in any case
                    url = re.sub(r"[\x00-\x20\x7f-\x9f]", "", html.unescape(value)).lower()
                    scheme = re.match(r"([a-z][a-z0-9+.-]*):", url)
                    ok = not scheme or scheme.group(1) in allowed[attr]
                    if attr == "src" and scheme and scheme.group(1) == "data":
                        ok = url.startswith("data:image/")
                    self.assertTrue(ok, (source, out))

    def test_accepted_images(self):
        for src in ("/hub-assets/a.png", "https://example.com/a.png", "data:image/png;base64,AAAA"):
            with self.subTest(src=src):
                self.check(f"see ![a *b*]({src})",
                           f'<p>see <img class="md-img" src="{src}" alt="a *b*" loading="lazy"></p>')

    def test_rejected_images_stay_text(self):
        for src in ("javascript:alert(1)", "data:text/html,hi", "relative.png"):
            with self.subTest(src=src):
                self.check(f"![alt]({src})", f"<p>![alt]({src})</p>")

    def test_html_is_escaped(self):
        self.check("# <i>\n\n<script>alert('x')</script> & \"q\"",
                   "<h3 class='md-h'>&lt;i&gt;</h3>\n"
                   "<p>&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt; &amp; &quot;q&quot;</p>")

    def test_inline_svg_from_hub_assets(self):
        write(self.root, "assets/diagram.svg", SVG)
        self.check("![d](/hub-assets/diagram.svg?inline)",
                   "<figure class='md-svg'><svg viewBox=\"0 0 10 10\" "
                   "xmlns=\"http://www.w3.org/2000/svg\"><rect width=\"10\" height=\"10\" /></svg></figure>")

    def test_inline_svg_missing_or_styled_falls_back_to_img(self):
        write(self.root, "assets/styled.svg",
              '<svg xmlns="http://www.w3.org/2000/svg"><style>rect{fill:red}</style><rect/></svg>')
        for name in ("styled.svg", "missing.svg"):
            with self.subTest(name=name):
                src = f"/hub-assets/{name}?inline"
                self.check(f"![d]({src})",
                           f'<p><img class="md-img" src="{src}" alt="d" loading="lazy"></p>')

    # a diagram written as raw HTML on one line, as the site's field notes write them
    FIGURE = ('<figure class="fn-diagram"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 420" fill="none" '
              "font-family=\"-apple-system,'Helvetica Neue',Arial,sans-serif\"><style>svg{color-scheme:light dark}"
              "@media(prefers-color-scheme:dark){svg{--acc:#a78bfa}}@media(prefers-color-scheme:light){svg{--acc:#7c3aed}}"
              '</style><text x="44" y="52" font-size="20" fill="var(--accent, var(--acc, #7c3aed))">THE PROMPT</text>'
              '<g stroke="currentColor" stroke-opacity="0.35"><path d="M224 196 v34"/></g><rect x="132" y="138" '
              'width="184" height="58" rx="14" fill="currentColor" fill-opacity="0.04"/></svg>'
              "<figcaption>The prompt defined an org chart, &amp; <em>93.6%</em> sat in the parent.</figcaption></figure>")

    def test_a_raw_html_figure_line_renders_its_svg_inline_with_its_caption(self):
        svg = ("<svg viewBox=\"0 0 880 420\" fill=\"none\" font-family=\"-apple-system,'Helvetica Neue',Arial,sans-serif\" "
               "xmlns=\"http://www.w3.org/2000/svg\"><text x=\"44\" y=\"52\" font-size=\"20\" "
               "fill=\"var(--accent, var(--acc, #7c3aed))\">THE PROMPT</text><g stroke=\"currentColor\" "
               "stroke-opacity=\"0.35\"><path d=\"M224 196 v34\" /></g><rect x=\"132\" y=\"138\" width=\"184\" "
               "height=\"58\" rx=\"14\" fill=\"currentColor\" fill-opacity=\"0.04\" /></svg>")
        figure = ("<figure class='md-svg'>" + svg + "<figcaption>The prompt defined an org chart, &amp; "
                  "<em>93.6%</em> sat in the parent.</figcaption></figure>")
        self.check("Before.\n\n" + self.FIGURE + "\n\nAfter.", "<p>Before.</p>\n" + figure + "\n<p>After.</p>")
        self.check("  " + self.FIGURE + "  ", figure)
        self.check("> " + self.FIGURE, "<blockquote class='md-quote'>" + figure + "</blockquote>")
        # a bare <svg> line, and a figure with no caption or an empty one
        bare = self.FIGURE[len('<figure class="fn-diagram">'):self.FIGURE.index("<figcaption>")]
        for source in (bare, "<figure>" + bare + "</figure>", "<figure>" + bare + " <figcaption> </figcaption></figure>"):
            with self.subTest(source=source[:40]):
                self.check(source, "<figure class='md-svg'>" + svg + "</figure>")

    def test_a_raw_html_figure_keeps_nothing_active(self):
        ns = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
        hostile = (f'<figure onclick="x()" id="f"><svg {ns} onload="x()"><script>alert(1)</script>'
                   '<rect width="1" height="1" onclick="x()" fill="url(http://evil.example/#a)"/>'
                   '<a href="https://evil.example"><circle r="1" style="fill:url(https://evil.example/x)"/></a>'
                   '<use href="https://evil.example/x.svg#a"/><use xlink:href="javascript:alert(1)"/>'
                   '<image href="https://evil.example/x.png"/><foreignObject><iframe src="https://evil.example">'
                   '</iframe><p>no</p></foreignObject><svg:style xmlns:svg="http://www.w3.org/2000/svg">'
                   '*{background:url(https://evil.example/y)}</svg:style><title>T<script>bad()</script></title></svg>'
                   '<figcaption><script>alert(2)</script><img src=x onerror="alert(3)">'
                   '<a href="javascript:alert(4)">cap</a></figcaption></figure>')
        out = serve.md_to_html(hostile)
        self.assertTrue(out.startswith("<figure class='md-svg'><svg xmlns="), out)
        self.assertTrue(out.endswith("<figcaption><a>cap</a></figcaption></figure>"), out)
        self.assertIsNone(re.search(r"\son\w*=", out), out)
        for word in ("script", "alert", "evil", "javascript", "foreignObject", "iframe", "image", "<img", "<p>",
                     "style", "background", "id="):
            with self.subTest(word=word):
                self.assertNotIn(word, out)

    def test_raw_html_that_is_not_one_clean_figure_stays_escaped_text(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
        for source in (f"<figure><figure>{svg}</figure></figure>",  # nested
                       f"<figure>{svg}",  # unclosed
                       f"{svg}</figure>",
                       f"<figure>{svg}</figure></figure>",
                       '<svg xmlns="http://www.w3.org/2000/svg"><g></svg>',  # not well-formed
                       f"<figure>{svg}<figcaption>a</figcaption>{svg}</figure>",  # a second SVG
                       f"<figure><p>first</p>{svg}</figure>",
                       f"<figure>{svg} <script>alert(1)</script></figure>",
                       f"<figure>{svg}</figcaption></figure>",
                       f"<figure>{svg}<figcaption>A</figcaption>extra</figcaption></figure>",
                       f"<figure>{svg}<figcaption>A</figure>B</figcaption></figure>",
                       f"<figure>{svg}<figcaption><figcaption>A</figcaption></figure>",
                       f'<figure title="unclosed>{svg}</figure>',
                       f"<figure\u00a0hidden>{svg}</figure>",  # no tag a browser reads as <figure>
                       f"<figure{svg}</figure>",
                       f"<svg class=\"c\">![x](https://example.invalid/i)</svg>",
                       f"{svg} trailing text",
                       f"Text then {svg}",
                       f"<figcaption>a</figcaption>{svg}",
                       '<svg xmlns="http://www.w3.org/2000/svg"><rect class="a"/></svg>',  # styling it would lose
                       '<svg xmlns="http://www.w3.org/2000/svg"><rect style="position:fixed"/></svg>',
                       '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>',
                       '<svg xmlns="http://www.w3.org/2000/svg">&nbsp;</svg>',
                       "<html><svg/></html>",
                       "<figure>\n" + svg + "\n</figure>",  # multi-line
                       svg.replace("><rect", ">\n<rect"),
                       f"Intro line\n{svg}"):  # a paragraph's continuation, as an image line is
            with self.subTest(source=source):
                # the paragraph main renders, Markdown and all: escaped HTML, never a figure
                para = "<p>" + serve.inline_md(" ".join(row.strip() for row in source.splitlines())) + "</p>"
                self.check(source, para)
                self.assertNotIn("<svg", para)

    def test_a_figure_s_quoted_attributes_are_read_as_a_browser_reads_them(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
        drawn = serve.md_to_html(f"<figure>{svg}</figure>")
        self.assertTrue(drawn.startswith("<figure class='md-svg'><svg"), drawn)
        for start in ('<figure title="A > B">', "<figure title='a\"b' data-x=1 hidden>", "<figure\tclass=x >"):
            with self.subTest(start=start):
                self.check(start + svg + "</figure>", drawn)

    def test_a_figure_in_a_fence_or_a_diff_stays_code(self):
        escaped = html.escape(self.FIGURE)
        self.check(f"```\n{self.FIGURE}\n```", f"<pre class='code-block'><code>{escaped}</code></pre>")
        self.check(f"```html\n{self.FIGURE}\n```", f"<pre class='code-block'><code>{escaped}</code></pre>")
        self.check(f"```diff\n+{self.FIGURE}\n-{self.FIGURE}\n```",
                   f"<pre class='code-block diff'><code>+{escaped}\n-{escaped}</code></pre>")
        self.check(f"    {self.FIGURE}", serve.md_to_html(self.FIGURE))  # no indented code: a figure as before


class FrontmatterCard(ProjectCase):
    """A document's leading frontmatter shows as a card (#47): main's rule, paragraph and rule
    with classes, spans and line breaks added, so every character of main's text is there."""
    NOTE = ('---\ntitle: "Baton: a relay"\ndate: "2026-06-19"\ntags: ["a a", "b"]\nrepo: plan-review-hub\n---\n'
            "# Field note\n\n- one\n  - two\n")

    def render(self, text):
        markdown = sys.modules["prh.markdown"]
        markdown._render_text.cache_clear()
        return markdown.md_file_to_html(write(self.root, "doc.md", text))

    @staticmethod
    def stripped(page):
        """A card's page with what the card adds taken out: main's bytes, if it kept the text."""
        page = re.sub(r"<span class='fm-[kv][^']*'>|</span>", "", page.replace(" <br>", " "))
        return page.replace(" class='md-hr fm-hr'", " class='md-hr'").replace("<p class='fm'>", "<p>")

    def test_a_field_note_s_frontmatter_shows_as_a_card(self):
        key = "<span class='fm-k'>%s:</span> <span class='fm-v%s'>%s</span>"
        card = ("<hr class='md-hr fm-hr'>\n<p class='fm'>" + " <br>".join([
            key % ("title", " fm-title", "&quot;Baton: a relay&quot;"), key % ("date", "", "&quot;2026-06-19&quot;"),
            key % ("tags", "", "[&quot;a a&quot;, &quot;b&quot;]"), key % ("repo", "", "plan-review-hub")])
            + "</p>\n<hr class='md-hr fm-hr'>")
        self.assertEqual(self.render(self.NOTE), card + "\n" + serve.md_to_html("# Field note\n\n- one\n  - two\n"))
        self.assertEqual(self.stripped(card), main_markdown().md_to_html(self.NOTE.split("# Field")[0]))
        # as the whole document, and with hub assets, which are never cached
        self.assertEqual(self.render(self.NOTE.split("# Field")[0]), card)
        page = self.render(self.NOTE + "![d](/hub-assets/none.svg)\n")
        self.assertTrue(page.startswith(card + "\n<h3"), page)

    def test_the_text_after_the_card_is_rendered_as_written(self):
        # Sol's case (#61, cycle 1): an unclosed fence keeps its last empty line, as on main.
        # Rejoining the lines after the card lost it, so a note after it moved.
        source = "---\ntitle: x\n---\n```\nsame needle\n\n"
        code = "<pre class='code-block'><code>same needle\n</code></pre>"
        self.assertTrue(self.render(source).endswith("<hr class='md-hr fm-hr'>\n" + code))
        self.assertEqual(self.stripped(self.render(source)), main_markdown().md_to_html(source))
        markdown = sys.modules["prh.markdown"]  # text with CR LF, a BOM or no final newline
        for text in (source.replace("\n", "\r\n"), source + "\n", source + "\ufeffx", source[:-2], source + "\r"):
            with self.subTest(text=text):
                self.assertEqual(self.stripped(markdown._render_text(text)), main_markdown().md_to_html(text))

    def test_every_branch_of_the_file_entry_point_keeps_the_text_after_the_card(self):
        # md_file_to_html renders text with hub assets, or over CACHE_MAX, on its own, and other
        # text through _render_text's cache, which misses, hits or renders past CACHE_MAX. Sol
        # (#61, cycle 2) put the rejoin back on one branch and only the browser noticed, so the
        # cycle 1 tail goes through the file on each, and the cache's counts show which one ran.
        markdown, main = sys.modules["prh.markdown"], main_markdown()
        tail, code = "```\nsame needle\n\n", "<pre class='code-block'><code>same needle\n</code></pre>"
        cases = (  # branch, value, what comes before the tail, change in (misses, hits, cached)
            ("hub assets", "/hub-assets/name", "", (0, 0, 0)), ("text over CACHE_MAX", "x", "words\n" * 30000, (0, 0, 0)),
            ("a cache miss", "x", "", (1, 0, 1)), ("a cache hit", "x", "", (0, 1, 0)),
            ("HTML over CACHE_MAX", "x", "&" * 30000 + "\n", (1, 0, 0)))
        markdown._render_text.cache_clear()
        for branch, value, body, change in cases:
            source = "---\ntitle: %s\n---\n%s%s" % (value, body, tail)
            with self.subTest(branch=branch):
                path, before = write(self.root, "doc.md", source), markdown._render_text.cache_info()
                page = markdown.md_file_to_html(path)  # as a plan's document is read
                after = markdown._render_text.cache_info()
                self.assertEqual((after.misses - before.misses, after.hits - before.hits,
                                  after.currsize - before.currsize), change)
                self.assertTrue(CARD in page and page.endswith(code), page[-200:])
                self.assertEqual(self.stripped(page), main.md_to_html(source))
                self.assertEqual(markdown.md_file_to_html(path, "utf-8"), page)  # as a research document is
        # a card whose closing line ends the file, on the cached branch and the uncached one
        card = ("<hr class='md-hr fm-hr'>\n<p class='fm'><span class='fm-k'>title:</span> "
                "<span class='fm-v fm-title'>%s</span></p>\n<hr class='md-hr fm-hr'>")
        for value in ("x", "/hub-assets/name"):
            with self.subTest(value=value):
                self.assertEqual(self.render("---\ntitle: %s\n---" % value), card % value)

    # each field docs/plan-format.md shows in code, and whether it makes a card
    DOC_FIELDS = {'tags: ["a,b"]': False, "note: word:": False, 'title: "**bold**"': False}
    # what it says in words: a phrase from it, and the sources that phrase answers for
    DOC_WORDS = (
        ("The file's first line is exactly `---`",
         [("---x\na: 1\n---\nx\n", False), ("----\na: 1\n---\nx\n", False), ("--- \na: 1\n---\nx\n", False)]),
        ("not even a space or a byte order mark", [(" ---\na: 1\n---\n", False), ("\ufeff---\na: 1\n---\n", False)]),
        ("which may be the file's last line", [("---\na: 1\n---", True)]),
        ("a colon, one or more spaces and a value", [("---\na:  1\n---\n", True)]),
        ("A key is a letter or `_`, then any letters, digits, `_` or `-`.",
         [("---\n_k-2: v\n---\n", True), ("---\n2k: v\n---\n", False)]),
        ("A tab after the colon, or a space at the end of the line, means no card.",
         [("---\na:\t1\n---\n", False), ("---\na: 1 \n---\n", False)]),
        ("quoted with `\"`, with no `\"` or `\\` inside, or quoted with `'`, with no `'` inside",
         [('---\na: "x: y"\n---\n', True), ('---\na: "x\\y"\n---\n', False), ("---\na: 'it''s'\n---\n", False)]),
        ("and none is empty", [("---\ntags: [a, \"b c\"]\n---\n", True), ("---\ntags: [a,,b]\n---\n", False)]),
        ("It doesn't start with any of `-?:,[]{}#&*!|>'\"%@` or a backtick.",
         [("---\na: -x\n---\n", False), ("---\na: %x\n---\n", False), ("---\na: x-\n---\n", True)]),
        ("It holds no quote, bracket, brace, `#`, asterisk or backtick, and no colon followed by a space",
         [("---\na: x # y\n---\n", False), ("---\na: x: y\n---\n", False)]),
        ("One backtick inside quotes formats nothing, but two quoted values that each hold one make code together",
         [('---\na: "x ` y"\n---\n', True), ('---\na: "x ` y"\nb: "z ` w"\n---\n', False)]),
        ("a `---` inside a code fence is code", [("---\na: 1\n```\n---\n```\n---\nx", False)]),
        ("an empty block (`---` and then `---`) is two rules", [("---\n---\nx", False)]))

    def test_every_example_the_docs_give_renders_as_they_say(self):
        # Sol (#61, cycle 2): the docs drifted from the code twice. Every field they show in code
        # needs a golden here, the card they show is the design note's HTML, and each rule they
        # state in words is pinned beside the phrase that states it.
        def read(*rel):
            with open(os.path.join(HERE, "..", *rel), encoding="utf-8") as f:
                return f.read()
        docs, main = read("docs", "plan-format.md"), main_markdown()
        section = docs[docs.index("#### Frontmatter\n"):docs.index("### Review plans\n")]
        example = re.search(r"\n```\n(---\n.*?\n---\n)```\n", section, re.S).group(1)
        self.assertIn("```html\n%s\n```" % self.render(example), read("references", "lists-and-card-design.md"))
        self.assertEqual(set(re.findall(r"`([A-Za-z_][\w-]*: [^`]*)`", section)), set(self.DOC_FIELDS))
        cases = [("---\n%s\n---\nx\n" % field, card) for field, card in self.DOC_FIELDS.items()]
        words = " ".join(section.split())
        for phrase, sources in self.DOC_WORDS:
            self.assertIn(phrase, words)
            cases += sources
        for source, card in cases:
            with self.subTest(source=source):
                page = self.render(source)
                self.assertEqual(CARD in page, card)
                self.assertEqual(self.stripped(page) if card else page, main.md_to_html(source))
        # the fallback's two cases show what the words say: code, and two rules
        self.assertIn("<pre class='code-block'><code>---</code></pre>", self.render("---\na: 1\n```\n---\n```\n---\nx"))
        self.assertEqual(self.render("---\n---\nx"), "<hr class='md-hr'>\n<hr class='md-hr'>\n<p>x</p>")

    def test_anything_else_is_main_s_bytes(self):
        hr, end = "<hr class='md-hr'>", "<hr class='md-hr'>\n<p>x</p>"
        for source, expected in (
                # #47's five: markup, no value, an empty entry, a bare indicator, an escape
                ("---\ntitle: **Notice**\n---\nx", f"{hr}\n<p>title: <strong>Notice</strong></p>\n{end}"),
                ("---\ntitle:\n---\nx", f"{hr}\n<p>title:</p>\n{end}"),
                ("---\ntags: [a,,b]\n---\nx", f"{hr}\n<p>tags: [a,,b]</p>\n{end}"),
                ("---\nkind: -\n---\nx", f"{hr}\n<p>kind: -</p>\n{end}"),
                ('---\nnote: "a\\q"\n---\nx', f"{hr}\n<p>note: &quot;a\\q&quot;</p>\n{end}"),
                # a "---" inside a fence, and a flow mapping
                ("---\na: 1\n```\n---\n```\n---\nx", f"{hr}\n<p>a: 1</p>\n<pre class='code-block'><code>---</code></pre>\n{end}"),
                ("---\na: {b: 1}\n---\nx", f"{hr}\n<p>a: {{b: 1}}</p>\n{end}"),
                ("---\n---\nx", f"{hr}\n{end}"), ("x\n---\na: 1\n---", "<p>x</p>\n<hr class='md-hr'>\n<p>a: 1</p>\n" + hr),
                (" ---\na: 1\n---\nx", f"{hr}\n<p>a: 1</p>\n{end}"), ("---\na: 1 \n---\nx", f"{hr}\n<p>a: 1</p>\n{end}"),
                # a quoted value main renders with markup, and a comma inside a quoted list entry
                ('---\ntitle: "**bold**"\n---\nx', f"{hr}\n<p>title: &quot;<strong>bold</strong>&quot;</p>\n{end}"),
                ('---\ntags: ["a,b"]\n---\nx', f"{hr}\n<p>tags: [&quot;a,b&quot;]</p>\n{end}")):
            with self.subTest(source=source):
                self.assertEqual(self.render(source), expected)
                self.assertEqual(expected, main_markdown().md_to_html(source))

    def test_fuzzed_frontmatter_keeps_main_s_text(self):
        rng = random.Random(4703)
        keys = ["title", "date", "tags", "x-y", "_k", "2k", "a b", "", "Title"]
        values = ['"q"', '"a: b"', '"a\\q"', "'s'", "'it''s'", "plain words", "a: b", "a:", "-", "- x", "~",
                  "[a, b]", '["a a", \'b\']', "[]", "[a,,b]", "[[a]]", "{b: 1}", "**b**", "*i*", "`c`", "a # c",
                  "<b>&amp;", "[l](/u)", "x\0y", "2026-06-19", "a  b", "&", "| x", "> q", "@x", "%x", "!x", "\xa0x"]
        # what follows the frontmatter: lists, unclosed fences, trailing empty lines and a BOM
        bodies = ([], ["", "- a", "  - b"], ["```", "same needle"], ["```", "same needle", ""], ["```diff", "-a", "", ""],
                  ["x", "", ""], ["\ufeffx"], ["```", "\ufeff", ""])
        markdown = sys.modules["prh.markdown"]
        for _ in range(3000):
            lines = ["%s:%s%s" % (rng.choice(keys), rng.choice((" ", "  ", "", "\t")), rng.choice(values))
                     for _ in range(rng.randint(0, 5))]
            source = "\n".join(["---"] + lines + [rng.choice(("---", "--- ", "***"))] + rng.choice(bodies))
            source = rng.choice(("", "", "\ufeff")) + source + rng.choice(("", "\n", "\n\n"))  # a final newline or not
            source = source.replace("\n", rng.choice(("\n", "\n", "\r\n", "\r")))
            # the rest of the document is md_to_html's, whatever it does with lists. A file read
            # turns CR LF into LF, so the text path is checked too.
            page, whole = self.render(source), serve.md_to_html(source)
            with self.subTest(source=source):
                self.assertEqual(self.stripped(page), whole)
                self.assertEqual(self.stripped(markdown._render_text(source)), whole)
                self.assertEqual(page == whole, CARD not in page)

    def test_card_css_loads_on_a_page_with_a_card_and_on_no_other(self):
        link = "/assets/card.css?v="
        write(self.plans, "a/plan.json", {"title": "A", "docs": ["one.md", "two.md"]})
        write(self.plans, "a/one.md", FrontmatterCard.NOTE)
        write(self.plans, "a/two.md", FrontmatterCard.NOTE)
        write(self.plans, "b/plan.json", {"title": "B", "docs": ["one.md"]})
        write(self.plans, "b/one.md", "---\ntitle: **Notice**\n---\nx\n")
        write(self.plans, "c/plan.json", {"title": "C", "docs": ["one.md", "two.md"]})  # the card second
        write(self.plans, "c/one.md", "plain\n")
        write(self.plans, "c/two.md", FrontmatterCard.NOTE)
        plans = serve.load_plans()
        pages = {p["id"]: serve.render_plan(p, plans, "") for p in plans}
        self.assertEqual((pages["a"].count(link), pages["a"].count(CARD)), (1, 2))
        self.assertEqual((pages["b"].count(link), pages["b"].count(CARD)), (0, 0))
        self.assertEqual((pages["c"].count(link), pages["c"].count(CARD)), (1, 1))
        research = sys.modules["prh.pages"]  # its documents are read from <plans>/../research
        for text, count in ((FrontmatterCard.NOTE, 1), ("---\ntitle:\n---\n", 0)):
            write(self.root, "research/r.md", text)
            self.assertEqual(research.render_doc(research.load_research_docs()[0], "").count(link), count)


# ─── page frame ──────────────────────────────────────────────────────────────

class PageFrame(ProjectCase):
    def test_the_sprite_goes_in_the_body_whatever_the_theme_holds(self):
        # a --theme stylesheet that quotes the empty sprite, and an icon no page draws from it
        theme = "/* <svg hidden width='0' height='0'></svg> <use href='#i-book'/> */"
        head, body = serve.render_index([], theme).split("</head>")
        self.assertIn(theme, head)
        used = set(re.findall(r"href='#i-([a-z]+)'", body))
        self.assertTrue(used)
        self.assertEqual(set(re.findall(r"<symbol id='i-([a-z]+)'", body)), used)

    def test_only_a_page_that_saves_notes_loads_the_outbox(self):
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        path = write(self.plans, "x/a.md", "# One\n")
        self.state_file("audits/a.json", {"id": "a", "title": "A"})
        plans = serve.load_plans()
        pages = sys.modules["prh.pages"]
        tags = lambda page: re.findall(r'<script src="/assets/([a-z-]+\.js)\?v=[0-9a-f]{8}" defer></script>', page)
        for view, page in (("plan", serve.render_plan(plans[0], plans, "")),
                           ("audit", serve.render_audit(serve.load_audits()[0], "")),
                           ("research", pages.render_doc({"id": "r", "title": "R", "tagline": "", "path": path}, ""))):
            # after hub.js, whose names it uses
            expected = ["hub.js", "anchors.js"]
            if view == "plan":
                expected.extend(("cite-editor.js", "cite-chips.js"))
            self.assertEqual(tags(page), [*expected, "anno-anchors.js", "cite-link.js", "sync.js"], view)
        # a frontmatter card changes neither (#47)
        write(self.plans, "x/a.md", FrontmatterCard.NOTE)
        for page, editor in ((serve.render_plan(plans[0], plans, ""), ["cite-editor.js", "cite-chips.js"]),
                             (pages.render_doc({"id": "r", "title": "R", "tagline": "", "path": path}, ""), [])):
            self.assertEqual((page.count(CARD), tags(page)), (1, ["hub.js", "anchors.js", *editor, "anno-anchors.js", "cite-link.js", "sync.js"]))
        for view, page in (("index", serve.render_index(plans, "")),
                           ("style guide", sys.modules["prh.styleguide"].render_styleguide(""))):
            self.assertEqual(tags(page), ["hub.js"], view)
            self.assertNotIn("sync.js", page, view)
        # nor does a page with no key, such as the 404
        self.assertNotIn("sync.js", sys.modules["prh.shell"].page_shell("404 Not Found", "", "", ""))

    def test_text_that_quotes_an_icon_adds_no_symbol(self):
        # the escaped markup survives sanitising with its quotes as written; no page draws i-book
        write(self.plans, "x/plan.json", {"docs": ["a.md"], "headline": "<p>&lt;use href='#i-book'/&gt;</p>"})
        write(self.plans, "x/a.md", "<use href='#i-book'/>\n")
        plans = serve.load_plans()
        page = serve.render_plan(plans[0], plans, "")
        self.assertIn("&lt;use href='#i-book'/&gt;", page)
        self.assertNotIn("i-book", sys.modules["prh.shell"].sprite(page))
        used = set(re.findall(r"<use href='#i-([a-z]+)'/>", page))
        self.assertEqual(set(re.findall(r"<symbol id='i-([a-z]+)'", page)), used)

    def test_every_outline_heading_can_take_the_focus(self):
        # hub.js focuses an outline link's target, which a bare heading refuses
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        path = write(self.plans, "x/a.md", "# One\n\n## Two\n")
        plans = serve.load_plans()
        doc = {"id": "r", "title": "R", "tagline": "", "path": path}
        for view, page in (("plan", serve.render_plan(plans[0], plans, "")),
                           ("research", sys.modules["prh.pages"].render_doc(doc, ""))):
            targets = re.findall(r"<a href='#([\w-]+--[\w-]+)'>", page)
            self.assertEqual(len(targets), 2, view)
            for hid in targets:
                with self.subTest(view=view, heading=hid):
                    self.assertRegex(page, rf"<h[34] class='md-h' id='{hid}' tabindex='-1'>")


# ─── heading ids ─────────────────────────────────────────────────────────────

class HeadingIds(ProjectCase):
    def ids(self, source, prefix="d"):
        markdown = sys.modules["prh.markdown"]
        return [hid for _, hid, _ in markdown.heading_ids(serve.md_to_html(source), prefix)[1]]

    def page(self, docs, **files):
        write(self.plans, "x/plan.json", {"docs": docs})
        for name in docs:
            write(self.plans, "x/" + name, files.get("text", "# Head\n"))
        plans = serve.load_plans()
        return serve.render_plan(plans[0], plans, "")

    def test_a_slug_is_the_headings_words_in_any_script(self):
        for heading, slug in (
                ("Roll-out: the `new` **API** & [docs](a.md)!", "roll-out-the-new-api-docs"),
                ("snake_case -- and__more", "snake-case-and-more"),
                ("Caf\u00e9 \u00fcber \u65e5\u672c\u8a9e", "caf\u00e9-\u00fcber-\u65e5\u672c\u8a9e"),
                # accents typed apart and vowel signs stay on their letters
                ("Cafe\u0301 \u0939\u093f\u0928\u094d\u0926\u0940", "cafe\u0301-\u0939\u093f\u0928\u094d\u0926\u0940"),
                ("\u26a0\ufe0f Risks \U0001f680", "risks"),
                ("!!! \u2014 ???", "section"),
                ("![a picture](/hub-assets/a.png)", "section")):
            with self.subTest(heading=heading):
                self.assertEqual(self.ids("## " + heading), ["d--" + slug])

    def test_repeats_are_numbered_and_never_meet(self):
        self.assertEqual(self.ids("# Why\n## Why 1\n## Why\n### Why\n#### why\n> # Why"),
                         ["d--why", "d--why-1", "d--why-2", "d--why-3", "d--why-4", "d--why-5"])
        self.assertEqual(self.ids("# Why\n# Why\n# Why 1"), ["d--why", "d--why-1", "d--why-1-1"])
        self.assertEqual(self.ids("# x\n" * 20000)[-1], "d--x-19999")

    def test_a_slug_stops_at_64_characters(self):
        self.assertEqual(self.ids("# " + "a" * 100), ["d--" + "a" * 64])
        self.assertEqual(self.ids("# " + "a" * 63 + " tail"), ["d--" + "a" * 63])  # no trailing hyphen
        self.assertEqual(self.ids(f"# {'b' * 70}\n# {'b' * 80}"), ["d--" + "b" * 64, "d--" + "b" * 64 + "-1"])

    def test_a_docs_prefix_depends_on_its_own_name_alone(self):
        ids = lambda page: re.findall(r"<h3 class='md-h' id='([^']+)'", page)
        of = {"a b.md": "a-b_bb7ef9--head", "a-b.md": "a-b--head", "a_b.md": "a-b_3dbf70--head"}
        for docs in (["a b.md", "a-b.md", "a_b.md"], ["a_b.md", "a b.md", "a-b.md"], ["a b.md"], ["a_b.md", "a-b.md"]):
            with self.subTest(docs=docs):
                self.assertEqual(ids(self.page(docs)), [of[name] for name in docs])
        # and a long name is cut like a heading, then told apart by its hash
        long = ids(self.page(["n" * 80 + ".md", "n" * 81 + ".md"]))
        self.assertEqual(len(set(long)), 2)
        for hid in long:
            self.assertRegex(hid, "^" + "n" * 64 + "_[0-9a-f]{6}--head$")

    def test_adding_removing_or_renaming_other_docs_never_moves_a_link(self):
        kept = {"a b.md": "a-b_bb7ef9--head", "a-b.md": "a-b--head"}
        # names that look like the others' ids, their slug or their file
        others = ["a-b-bb7ef9.md", "a-b_bb7ef9.md", "a_b.md", "A-b.md", "a-b", "a b", "z.md"]
        for docs in ([*kept], ["a b.md"], ["a-b.md"], [*others, *kept], [*kept, *others[::-1]],
                     *([other, *kept] for other in others)):
            with self.subTest(docs=docs):
                found = re.findall(r"<h3 class='md-h' id='([^']+)'", self.page(docs))
                self.assertEqual(len(set(found)), len(docs))
                for name, hid in zip(docs, found):
                    if name in kept:
                        self.assertEqual(hid, kept[name])

    def test_a_long_run_of_punctuation_slugs_quickly(self):
        self.assertEqual(render_in_child(["a" + "!" * 600000, "<" * 128000, "a" + "<b" * 64000], "slugify"), [])

    def test_hostile_names_and_headings_render_in_linear_time(self):
        def seconds(docs, text="# Head"):
            best = 60
            for run in range(3):
                write(self.plans, "x/plan.json", {"docs": docs})
                write(self.plans, "x/a.md", f"{text}\n\nrun {run} {docs[0][:9]}\n")  # so no cache answers
                plans = serve.load_plans()
                start = time.process_time()
                serve.render_plan(plans[0], plans, "")
                best = min(best, time.process_time() - start)
            return best

        for case, page in (("name", lambda n: seconds(["<" * n + ".md", "a.md"])),
                           ("heading", lambda n: seconds(["a.md"], "# " + "<" * n))):
            with self.subTest(case=case):
                small, middle, large = page(8000), page(32000), page(128000)
                # 10 times d105498's time for the heading (7 ms; 0.4 ms for the name)
                self.assertLess(large, 0.07, (small, middle, large))
                self.assertLess(large, 8 * max(middle, 0.01), (small, middle, large))  # four times the text
        # a name is plain text, not HTML: its tags and entities are only characters
        self.assertLess(seconds(["&#" + "9" * 5000 + ";.md", "a.md"]), 0.07)
        self.assertIn("id='rampd-b_", self.page(["R&amp;D <b>.md"], text="# Head\n"))

    def test_hostile_headings_and_names_stay_inside_their_id(self):
        text = "# \"'><script>alert(1)</script>\n## [x](javascript:alert(1)) id='main'\n"
        page = self.page(["a'\"<b>.md"], text=text)
        ids = re.findall(r"<h[34] class='md-h' id='([^']*)' tabindex='-1'>", page)
        self.assertEqual(len(ids), 2)
        for hid in ids:
            self.assertRegex(hid, r"^[\w-]+--[\w-]+$")
            self.assertEqual(page.count(f"href='#{hid}'"), 1)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn('href="javascript', page)

    def test_an_outline_link_finds_an_id_that_is_not_ascii(self):
        # a.hash percent-encodes it, so hub.js reads the attribute, and decodes the address bar's
        self.assertIn("<li><a href='#a--\u65e5\u672c'>\u65e5\u672c</a></li>", self.page(["a.md"], text="# \u65e5\u672c\n"))
        script = read(os.path.join(HERE, "..", "assets", "hub.js"))
        self.assertIn("byId(a.getAttribute('href').slice(1))", script)
        self.assertIn("byId(decodeURIComponent(location.hash.slice(1)))", script)


# ─── render cache ────────────────────────────────────────────────────────────

class RenderCache(ProjectCase):
    def page(self):
        plans = serve.load_plans()
        return serve.render_plan(plans[0], plans, "")

    def test_an_edited_document_renders_again(self):
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "first words")
        self.assertIn("<p>first words</p>", self.page())
        write(self.plans, "x/a.md", "second, longer words")
        self.assertIn("<p>second, longer words</p>", self.page())

    def test_an_edit_stat_cannot_see_renders_again(self):
        # on Windows ctime is when a file was made, so an edit in place that keeps the
        # size and puts the old mtime back changes nothing os.stat shows
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        path = write(self.plans, "x/a.md", "Alpha words")
        self.assertIn("<p>Alpha words</p>", self.page())
        same = os.stat(path)
        write(self.plans, "x/a.md", "Bravo words")
        with mock.patch("os.stat", return_value=same):
            self.assertIn("<p>Bravo words</p>", sys.modules["prh.markdown"].md_file_to_html(path))

    def test_an_inline_svg_is_never_stale(self):
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "![d](/hub-assets/diagram.svg?inline)")
        write(self.root, "assets/diagram.svg", SVG)
        self.assertIn('width="10"', self.page())
        write(self.root, "assets/diagram.svg", SVG.replace('width="10"', 'width="7"'))
        self.assertIn('width="7"', self.page())

    def test_an_outline_follows_its_document(self):
        # outlines are cached by the rendered text they are read from
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "## First heading\n")
        self.assertIn(">First heading</a>", self.page())
        write(self.plans, "x/a.md", "## Other heading\n")
        page = self.page()
        self.assertIn(">Other heading</a>", page)
        self.assertNotIn(">First heading</a>", page)

    def test_a_document_that_renders_oversized_is_not_remembered(self):
        markdown = sys.modules["prh.markdown"]
        text = "<" * 40_000  # 40 KB of text, 160 KB of HTML
        path = write(self.plans, "x/a.md", text)
        self.assertLessEqual(sys.getsizeof(text), markdown.CACHE_MAX)
        markdown._render_text.cache_clear()
        rendered = markdown.md_file_to_html(path)
        self.assertGreater(sys.getsizeof(rendered), markdown.CACHE_MAX)
        self.assertEqual(rendered, markdown.md_to_html(text))
        self.assertEqual(markdown._render_text.cache_info().currsize, 0)

    def test_an_oversized_document_is_outlined_but_not_remembered(self):
        pages = sys.modules["prh.pages"]
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "## Big heading\n\n" + "word " * 40000)
        pages._outlined.cache_clear()
        self.assertIn(">Big heading</a>", self.page())
        self.assertEqual(pages._outlined.cache_info().currsize, 0)
        write(self.plans, "x/a.md", "## Small heading\n")
        self.assertIn(">Small heading</a>", self.page())
        self.assertEqual(pages._outlined.cache_info().currsize, 1)

    def test_an_oversized_document_is_rendered_but_not_remembered(self):
        markdown = sys.modules["prh.markdown"]
        write(self.plans, "x/plan.json", {"docs": ["a.md"]})
        write(self.plans, "x/a.md", "Big words.\n\n" + "word " * 40000)
        markdown._render_text.cache_clear()
        self.assertIn("<p>Big words.</p>", self.page())
        self.assertEqual(markdown._render_text.cache_info().currsize, 0)
        write(self.plans, "x/a.md", "Small words.")
        self.assertIn("<p>Small words.</p>", self.page())
        self.assertEqual(markdown._render_text.cache_info().currsize, 1)

    def test_reading_makes_no_state_folder(self):
        # only a write makes the folder it writes into
        write(self.plans, "x/plan.json", {"docs": []})
        plans = serve.load_plans()
        serve.render_index(plans, "")
        serve.render_plan(plans[0], plans, "")
        for key in ("x", "team/x"):
            serve.load_annotations(key), serve.load_removed(key), serve.get_feedback(key)
        folders = ("annotations", "annotations-removed", "feedback")
        self.assertEqual([f for f in folders if os.path.exists(os.path.join(self.state, f))], [])
        serve.edit_annotation("x", "n1", "text"), serve.remove_annotation("x", "n1")
        self.assertEqual([f for f in folders if os.path.exists(os.path.join(self.state, f))], [])
        self.assertIsNotNone(sys.modules["prh.state"].append_annotation("x", {"id": "n1", "srckey": "x"}))
        self.assertIsNotNone(serve._append_removed_event("x", {"op": "add", "id": "c1", "srckey": "x"}))
        self.assertEqual(sys.modules["prh.state"].save_feedback("x", {"planId": "x"})[0], True)
        self.assertEqual([f for f in folders if os.path.isdir(os.path.join(self.state, f))], list(folders))


class PlanDiscovery(ProjectCase):
    def test_only_folders_inside_the_plans_directory_are_listed(self):
        outside = os.path.join(self.root, "outside")
        write(outside, "evil/plan.json", {})
        write(outside, "hubby/plans/x/plan.json", {})
        write(self.plans, "real/plan.json", {})
        write(self.plans, "hub-in/plans/inner/plan.json", {})
        write(self.plans, "hub-out/plan.json", {})
        write(self.plans, "plan/plans/z/plan.json", {})
        os.makedirs(os.path.join(self.plans, "hub-linked"))
        for target, link in ((os.path.join(outside, "evil"), "out-link"), ("real", "in-link"),
                             (os.path.join(outside, "hubby"), "hub-link-out"),
                             (os.path.join(outside, "hubby", "plans"), "hub-out/plans"),
                             (os.path.join(self.plans, "hub-in", "plans"), "hub-linked/plans")):
            os.symlink(target, os.path.join(self.plans, link))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            plans = serve.load_plans()
            outer = sys.modules["prh.loader"]._load_generic(os.path.join(outside, "hubby", "plans"))
        self.assertEqual([(p["id"], p["_is_hub"], p.get("_child_count")) for p in plans],
                         [("hub-in", True, 1), ("hub-linked", True, 1), ("in-link", False, None), ("real", False, None)])
        self.assertEqual(outer, [])
        for name, reason in (("hub-link-out", "resolves outside"), ("hub-out", "resolves outside"),
                             ("out-link", "resolves outside"), ("plan", "'plan' is a reserved")):
            self.assertIn(f"skipping {os.path.join(self.plans, name)}: {reason}", err.getvalue())
        self.assertIn(f"skipping {os.path.join(outside, 'hubby', 'plans', 'x')}: resolves outside", err.getvalue())

    def test_a_link_that_is_no_symlink_is_resolved_too(self):
        # a Windows directory junction: is_symlink() says no, realpath follows it
        loader = sys.modules["prh.loader"]
        write(self.root, "outside/evil/plan.json", {})
        write(self.plans, "real/plan.json", {})
        os.symlink(os.path.join(self.root, "outside", "evil"), os.path.join(self.plans, "junction"))
        scandir = os.scandir

        class Junction:
            def __init__(self, entry):
                self.name, self.path = entry.name, entry.path

            def is_dir(self):
                return True

            def is_symlink(self):
                return False

        @contextlib.contextmanager
        def junctions(path):
            with scandir(path) as it:
                yield [Junction(e) if e.name == "junction" else e for e in it]

        with mock.patch.object(loader.os, "scandir", junctions), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual([p["id"] for p in serve.load_plans()], ["real"])
            self.assertIsNone(version_folder("junction"))
        self.assertIn("junction: resolves outside", err.getvalue())


def version_folder(key):
    return (sys.modules["prh.loader"].plan_for_version(key) or {}).get("_dir")


class VersionLookup(ProjectCase):
    """The version poll's lookup reads what find_plan reads, every poll."""

    def test_the_poll_follows_every_change_to_a_level(self):
        loader = sys.modules["prh.loader"]
        a, b, c = (os.path.join(self.plans, n) for n in "abc")
        write(self.plans, "a/plan.json", {"id": "alpha"})
        write(self.plans, "b/plan.json", {"id": "beta"})
        self.assertEqual((version_folder("alpha"), version_folder("beta"), version_folder("a")), (a, b, None))
        # text it has seen is not parsed again
        misses = loader._parsed.cache_info().misses
        self.assertEqual(version_folder("beta"), b)
        self.assertEqual(loader._parsed.cache_info().misses, misses)
        # an id changed in place, at the same size and with its old mtime
        path = os.path.join(b, "plan.json")
        old = os.stat(path)
        with open(path, "r+", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": "betb"}))
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual((os.stat(path).st_size, os.stat(path).st_mtime_ns), (old.st_size, old.st_mtime_ns))
        self.assertEqual((version_folder("beta"), version_folder("betb")), (None, b))
        # a plan added, one removed, and a leaf that becomes a sub-hub
        write(self.plans, "c/plan.json", {})
        self.assertEqual(version_folder("c"), c)
        shutil.rmtree(a)
        self.assertIsNone(version_folder("alpha"))
        write(self.plans, "c/plans/x/plan.json", {})
        self.assertEqual((version_folder("c"), version_folder("c/x")), (None, os.path.join(c, "plans", "x")))
        write(self.plans, "c/plans/x/plan.json", {"id": "y"})
        self.assertEqual((version_folder("c/x"), version_folder("c/y")), (None, os.path.join(c, "plans", "x")))

    def test_the_poll_follows_an_edit_stat_cannot_see(self):
        # a timestamp a second or two coarse, say: the poll goes by what the files say
        loader = sys.modules["prh.loader"]
        path = write(self.plans, "b/plan.json", {"id": "alpha"})
        with mock.patch.object(loader, "file_version", lambda st: 0):
            self.assertEqual(version_folder("alpha"), os.path.dirname(path))
            write(self.plans, "b/plan.json", {"id": "bravo"})
            self.assertEqual((version_folder("alpha"), version_folder("bravo")), (None, os.path.dirname(path)))

    def test_a_failed_read_is_not_remembered(self):
        loader = sys.modules["prh.loader"]
        path = write(self.plans, "b/plan.json", {"id": "beta"})
        read = loader.read_text
        flaky = lambda p, *args: (_ for _ in ()).throw(OSError("busy")) if p == path else read(p, *args)
        with mock.patch.object(loader, "read_text", flaky):
            self.assertIsNone(version_folder("beta"))
        self.assertEqual(version_folder("beta"), os.path.dirname(path))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs folder permissions")
    def test_a_forced_openspec_source_leaves_the_plans_folder_alone(self):
        loader = sys.modules["prh.loader"]
        write(self.root, "openspec/changes/demo/proposal.md", "# Demo")
        serve.CFG["source"] = "openspec"
        os.chmod(self.plans, 0)
        self.addCleanup(os.chmod, self.plans, 0o700)
        with mock.patch.object(loader, "REPO", self.root):
            self.assertEqual(version_folder("demo"), os.path.join(self.root, "openspec", "changes", "demo"))

    def test_large_metadata_is_not_kept(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "a/plan.json", {"tagline": "x" * 20000})
        size = loader._parsed.cache_info().currsize
        self.assertEqual(version_folder("a"), os.path.join(self.plans, "a"))
        self.assertEqual(loader._parsed.cache_info().currsize, size)
        write(self.plans, "a/plan.json", {"tagline": "x"})
        version_folder("a")
        self.assertEqual(loader._parsed.cache_info().currsize, min(size + 1, 256))

    def test_the_metadata_limit_counts_bytes(self):
        loader = sys.modules["prh.loader"]
        # 5,000 characters and 20,000 bytes of UTF-8
        write(self.plans, "a/plan.json", json.dumps({"tagline": "\U0001F600" * 5000}, ensure_ascii=False))
        loader._parsed.cache_clear()
        self.assertEqual(version_folder("a"), os.path.join(self.plans, "a"))
        self.assertEqual(loader._parsed.cache_info().currsize, 0)

    def test_metadata_that_is_not_an_object_is_skipped(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "good/plan.json", {})
        write(self.plans, "hub/plans/leaf/plan.json", {})
        for text in ("[]", "5", '"x"', "null", '[{"id": "bad"}]'):
            with self.subTest(text=text):
                write(self.plans, "bad/plan.json", text)
                write(self.plans, "hub/plan.json", text)
                self.assertEqual((version_folder("bad"), version_folder("good")),
                                 (None, os.path.join(self.plans, "good")))
                self.assertEqual([p["id"] for p in serve.load_plans()], ["good", "hub"])
                write(self.root, "openspec/changes/demo/plan.json", text)
                write(self.root, "openspec/changes/demo/proposal.md", "# Demo")
                with mock.patch.dict(serve.CFG, source="openspec"), mock.patch.object(loader, "REPO", self.root):
                    self.assertEqual([p["title"] for p in serve.load_plans()], ["Demo"])

    def test_a_filesystem_without_file_ids_matches_by_text_only(self):
        loader = sys.modules["prh.loader"]
        nameless = mock.Mock(st_ino=0, st_dev=1)  # as some network and FAT volumes answer
        with mock.patch.object(os, "stat", return_value=nameless):
            self.assertFalse(loader._within(os.path.join(self.root, "a"), os.path.join(self.root, "b")))

    def test_another_windows_drive_is_outside(self):
        loader = sys.modules["prh.loader"]
        with mock.patch.object(os.path, "commonpath", ntpath.commonpath):
            self.assertFalse(loader._within("C:\\hub\\plans", "D:\\hub\\plans\\a"))
            self.assertTrue(loader._within("C:\\hub\\plans", "C:\\hub\\plans\\a"))


class LinkedFiles(ProjectCase):
    """A document linked in from outside the folder that lists it is not shown."""

    def link(self, target, rel):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)
        return path

    def test_a_plan_document_outside_its_folder_is_left_out(self):
        loader = sys.modules["prh.loader"]
        outside = write(self.root, "outside/notes.md", "External words.\n")
        write(self.plans, "other/plan.json", {})
        neighbour = write(self.plans, "other/proposal.md", "Neighbour words.\n")
        write(self.plans, "alpha/plan.json", {})
        write(self.plans, "alpha/specs/real.md", "Own words.\n")
        self.link(outside, "plans/alpha/outside.md")
        self.link(neighbour, "plans/alpha/neighbour.md")
        self.link(os.path.dirname(outside), "plans/alpha/linked")
        self.link(os.path.join(self.plans, "alpha", "specs", "real.md"), "plans/alpha/inside.md")
        plan = loader.find_plan("alpha")
        for name in ("outside.md", "neighbour.md", "linked/notes.md", "../other/proposal.md",
                     "../../outside/notes.md", outside):
            with self.subTest(name=name):
                self.assertIsNone(loader.plan_doc_html(plan, name))
        for name in ("inside.md", "specs/real.md"):
            with self.subTest(name=name):
                self.assertEqual(loader.plan_doc_html(plan, name), "<p>Own words.</p>")
        write(self.plans, "alpha/plan.json", {"docs": ["outside.md", "inside.md"]})
        page = serve.render_plan(loader.find_plan("alpha"), serve.load_plans(), "")
        self.assertIn("Own words.", page)
        self.assertNotIn("External words.", page)
        self.assertNotIn("outside.md", page)

    def test_a_plan_folder_linked_within_the_plans_folder_keeps_its_documents(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "store/alpha/proposal.md", "Own words.\n")
        write(self.plans, "store/alpha/plan.json", {})
        self.link(os.path.join(self.plans, "store", "alpha"), "plans/alpha")
        self.assertEqual(loader.plan_doc_html(loader.find_plan("alpha"), "proposal.md"), "<p>Own words.</p>")

    def test_openspec_documents_linked_from_outside_are_not_read(self):
        loader = sys.modules["prh.loader"]
        proposal = write(self.root, "outside/change/proposal.md", "# External title\n\nExternal words.\n")
        write(self.root, "openspec/changes/own/tasks.md", "Own words.\n")
        self.link(proposal, "openspec/changes/own/proposal.md")
        self.link(os.path.dirname(proposal), "openspec/changes/linked")
        serve.CFG["source"] = "openspec"
        with mock.patch.object(loader, "REPO", self.root):
            plans = {p["id"]: p for p in serve.load_plans()}
            for pid, plan in plans.items():
                with self.subTest(plan=pid):
                    self.assertEqual((plan["title"], plan["tagline"]), ("Untitled plan", ""))
                    self.assertIsNone(loader.plan_doc_html(plan, "proposal.md"))
            self.assertEqual(loader.plan_doc_html(plans["own"], "tasks.md"), "<p>Own words.</p>")

    def listed_ids(self, folder, suffix, content, load):
        """The ids load() lists from a folder holding a file, a link to it, and a
        link to a file outside the folder."""
        real = write(self.root, f"{folder}/real{suffix}", content("real"))
        self.link(write(self.root, f"outside/leak{suffix}", content("leak")), f"{folder}/leak{suffix}")
        self.link(real, f"{folder}/same{suffix}")
        return [d["id"] for d in load()]

    def test_research_documents_outside_the_folder_are_not_listed(self):
        loader = sys.modules["prh.loader"]
        found = self.listed_ids("research", ".md", lambda name: f"# {name}\n", loader.load_research_docs)
        self.assertEqual(found, ["real", "same"])

    def test_audits_outside_the_folder_are_not_listed(self):
        found = self.listed_ids("state/audits", ".json", lambda name: {"title": name}, serve.load_audits)
        self.assertEqual(found, ["real", "same"])

    def test_the_audits_folder_may_itself_be_a_link(self):
        write(self.root, "shared/real.json", {"title": "Real"})
        serve.CFG["auditsDir"] = self.link(os.path.join(self.root, "shared"), "audits")
        self.assertEqual([a["id"] for a in serve.load_audits()], ["real"])

    def test_a_linked_plan_json_loads_from_inside_or_outside(self):
        # plan.json only describes a plan, so it is read through any link; its documents must stay inside
        self.link(write(self.plans, "a/meta/plan.json", {"title": "Linked inside"}), "plans/a/plan.json")
        self.link(write(self.root, "outside/plan.json", {"title": "Linked outside"}), "plans/b/plan.json")
        plans = serve.load_plans()
        self.assertEqual([p["title"] for p in plans], ["Linked inside", "Linked outside"])
        self.assertEqual((version_folder("a"), version_folder("b")),
                         (os.path.join(self.plans, "a"), os.path.join(self.plans, "b")))
        for plan in plans:
            self.assertIn(plan["title"], serve.render_plan(plan, plans, ""))
        self.assertIn("Linked outside", serve.render_index(plans, ""))

    def test_a_research_document_linked_within_the_folder_renders(self):
        loader = sys.modules["prh.loader"]
        self.link(write(self.root, "research/real.md", "# Real notes\n\nOwn words.\n"), "research/same.md")
        self.link(write(self.root, "outside/leak.md", "# Leak\n\nExternal words.\n"), "research/leak.md")
        docs = {d["id"]: d for d in loader.load_research_docs()}
        self.assertEqual(sorted(docs), ["real", "same"])
        self.assertEqual(docs["same"]["title"], "Real notes")
        page = sys.modules["prh.pages"].render_doc(docs["same"], "")
        self.assertIn("Own words.", page)
        self.assertNotIn("External words.", page)


class OtherSpellings(ProjectCase):
    """Where the volume ignores case or accent form, as macOS does by default, a link
    may spell a folder another way. Containment goes by the folder, not its spelling."""

    NAME = "Caf\u00e9"  # the project's folder, composed
    VARIANTS = {"case": "CAF\u00c9", "decomposed": "Cafe\u0301"}

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.root, self.NAME)
        self.plans = os.path.join(self.home, "plans")
        os.makedirs(self.plans)
        serve.CFG.update(plansDir=self.plans, stateDir=os.path.join(self.home, "state"))
        self.variants = {kind: name for kind, name in self.VARIANTS.items()
                         if os.path.isdir(os.path.join(self.root, name))}
        if not self.variants:
            self.skipTest("this volume tells the spellings apart")

    def link(self, variant, target, rel):
        """A link at rel to target, both under the project, spelling its folder as variant."""
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(os.path.join(self.root, variant, target), path)

    def test_links_that_stay_inside_still_work(self):
        loader, mockups, assets = (sys.modules["prh." + name] for name in ("loader", "mockups", "hub_assets"))
        write(self.home, "plans/alpha/plan.json", {})
        write(self.home, "plans/alpha/doc.md", "Own words.\n")
        write(self.home, "plans/alpha/mock.html", "<p>mock</p>")
        write(self.home, "plans/store/plans/leaf/plan.json", {})
        write(self.home, "research/real.md", "# Real\n")
        write(self.home, "state/audits/real.json", {})
        write(self.home, "assets/real.svg", SVG)
        for kind, variant in self.variants.items():
            self.link(variant, "plans/alpha/doc.md", f"plans/alpha/{kind}.md")
            self.link(variant, "plans/alpha/mock.html", f"plans/alpha/{kind}.html")
            self.link(variant, "plans/store", f"plans/hub-{kind}")
            self.link(variant, "plans/alpha", f"plans/same-{kind}")  # a whole plan folder
            self.link(variant, "research/real.md", f"research/{kind}.md")
            self.link(variant, "state/audits/real.json", f"state/audits/{kind}.json")
            self.link(variant, "assets/real.svg", f"assets/{kind}.svg")
        plan = loader.find_plan("alpha")
        for kind in self.variants:
            with self.subTest(kind=kind):
                self.assertEqual(loader.plan_doc_html(plan, f"{kind}.md"), "<p>Own words.</p>")
                self.assertIsNotNone(mockups.resolve_mock_path(plan["_dir"], f"{kind}.html"))
                self.assertEqual(loader.resolve_hub(f"hub-{kind}"), (f"hub-{kind}",))
                self.assertIn(f"hub-{kind}", [p["id"] for p in serve.load_plans()])
                self.assertIn(kind, [d["id"] for d in loader.load_research_docs()])
                self.assertIn(kind, [a["id"] for a in serve.load_audits()])
                self.assertIsNotNone(assets.hub_asset_file(f"{kind}.svg"))
                linked = loader.find_plan(f"same-{kind}")
                self.assertEqual(loader.plan_doc_html(linked, "doc.md"), "<p>Own words.</p>")
                self.assertIsNotNone(mockups.resolve_mock_path(linked["_dir"], "mock.html"))

    def test_links_that_leave_are_still_refused(self):
        loader, mockups = sys.modules["prh.loader"], sys.modules["prh.mockups"]
        write(self.home, "plans/alpha/plan.json", {})
        write(self.home, "outside/doc.md", "External words.\n")
        write(self.home, "outside/mock.html", "<p>external</p>")
        write(self.home, "outside/plans/leaf/plan.json", {})
        for kind, variant in self.variants.items():
            self.link(variant, "outside/doc.md", f"plans/alpha/{kind}.md")
            self.link(variant, "outside/mock.html", f"plans/alpha/{kind}.html")
            self.link(variant, "outside", f"plans/hub-{kind}")
        plan = loader.find_plan("alpha")
        for kind in self.variants:
            with self.subTest(kind=kind):
                self.assertIsNone(loader.plan_doc_html(plan, f"{kind}.md"))
                self.assertIsNone(mockups.resolve_mock_path(plan["_dir"], f"{kind}.html"))
                self.assertIsNone(loader.resolve_hub(f"hub-{kind}"))


# ─── inline HTML: a plan's headline and an audit's why ───────────────────────

EXAMPLES = os.path.join(serve.REPO, "examples")
HTML_TAGS = {"p", "br", "strong", "b", "em", "i", "code", "ul", "ol", "li", "a"}


def inline_html_problem(out):
    """Why sanitised output is unsafe or malformed, or None. Every tag must be an
    allowed one with no attribute but an <a>'s checked href, nothing else may hold
    a < or >, and the tags must nest."""
    stack = []
    for m in re.finditer(r'<(/?)([a-z]+)( href="([^"<>]*)")?>|[<>]', out):
        if m.group(0) in "<>" or m.group(2) not in HTML_TAGS:
            return f"stray markup {m.group(0)!r}"
        if m.group(3):
            if m.group(1) or m.group(2) != "a":
                return f"an attribute on {m.group(0)!r}"
            # as a browser reads it: entities decoded, and the scheme with no
            # whitespace or control characters and in any case
            url = re.sub(r"[\x00-\x20\x7f-\x9f]", "", html.unescape(m.group(4))).lower()
            scheme = re.match(r"([a-z][a-z0-9+.-]*):", url)
            if scheme and scheme.group(1) not in ("http", "https", "mailto"):
                return f"a {scheme.group(1)}: link"
        if m.group(2) == "br":
            if m.group(1):
                return "</br>"
        elif m.group(1):
            if not stack or stack.pop() != m.group(2):
                return f"misnested {m.group(0)!r}"
        else:
            stack.append(m.group(2))
    return f"unclosed {stack}" if stack else None


class InlineHtml(ProjectCase):
    HOSTILE = [
        ("<script>alert(1)</script>ok", "ok"),
        ("<SCRIPT >alert(1)", ""),
        ("<img src=x onerror=alert(1)>ok", "ok"),
        ('<img src="x" onerror="fetch(\'/submit\',{method:\'POST\'})">ok', "ok"),
        ("<svg onload=alert(1)><circle r=1 /></svg>ok", "ok"),
        ("<svg><script>alert(1)</script></svg>ok", "ok"),
        ("<math><mi xlink:href=javascript:alert(1)>x</mi></math>ok", "ok"),
        ("<iframe src=/plan/x>fallback</iframe>ok", "ok"),
        ("<style>body{display:none}</style>ok", "ok"),
        ("<template><img src=x onerror=alert(1)></template>ok", "ok"),
        ("<object data=x>fallback</object>ok", "ok"),
        ("<embed src=x>ok", "ok"),
        ("<textarea><img src=x onerror=alert(1)></textarea>ok", "ok"),
        ('<b style="position:fixed;inset:0">x</b>', "<b>x</b>"),
        ('<p class="card" onclick="alert(1)">x</p>', "<p>x</p>"),
        ('<p id="doc-0">x</p>', "<p>x</p>"),
        ('<p id="prev-0">x</p>', "<p>x</p>"),
        ('<a id="h-0-0" name="h-0-0" href="#doc-0">x</a>', '<a href="#doc-0">x</a>'),
        ("<b><i>open", "<b><i>open</i></b>"),
        ("<b><i>x</b>y</i>", "<b><i>x</i></b>y"),
        ("</b>stray</p></div>", "stray"),
        ("<a href=/a>a<a href=/b>b</a>c</a>", '<a href="/a">ab</a>c'),
        ("<p>one<p>two<ul><li>x</ul>", "<p>one</p><p>two</p><ul><li>x</li></ul>"),
        ("<div><span>kept text</span></div>", "kept text"),
        ("<!-- <script>alert(1)</script> -->ok", "ok"),
        ("<!DOCTYPE html><?xml version='1.0'?>ok", "ok"),
        ("a </script> b", "a  b"),
        ("<code>&lt;/script&gt;</code>", "<code>&lt;/script&gt;</code>"),
        ('"><script>alert(1)</script>', '"&gt;'),
        ("<a href='/x\" onmouseover=\"alert(1)'>x</a>", '<a href="/x&quot; onmouseover=&quot;alert(1)">x</a>'),
        ('<b title="a>b" onclick=x>t</b>', "<b>t</b>"),
        ("&amp;lt;script&amp;gt;", "&amp;lt;script&amp;gt;"),
        ("&lt;img src=x onerror=alert(1)&gt;", "&lt;img src=x onerror=alert(1)&gt;"),
    ]
    # each stays text in an <a> with no href
    HOSTILE_URLS = [
        "javascript:alert(1)", "JaVaScRiPt:alert(1)", " javascript:alert(1)",
        "java\tscript:alert(1)", "java\nscript:alert(1)", "java\x01script:alert(1)",
        "\x00javascript:alert(1)", "java&#x09;script:alert(1)", "java&Tab;script:alert(1)",
        "&#106;avascript:alert(1)", "&#x6A;&#x61;vascript:alert(1)", "javascript&colon;alert(1)",
        "data:text/html,<script>alert(1)</script>", "DATA:text/html;base64,PHNjcmlwdD4=",
        "vbscript:msgbox(1)", "file:///etc/passwd",
    ]
    # each must come out safe, though the text kept differs between parser versions
    TRICKY = [
        "<!--><script>alert(1)</script>-->", "<!--!><script>alert(1)</script>-->",
        "<noscript><p title=\"</noscript><img src=x onerror=alert(1)>\"></noscript>",
        "<svg><title></svg><img src=x onerror=alert(1)>", "<![CDATA[<script>alert(1)</script>]]>",
        "<![x[<script>alert(1)</script>", "<scr<script>ipt>alert(1)</script>", "<a href=\"javascript:x",
        "<p <img src=x onerror=alert(1)>>", "<b/onclick=alert(1)>x", "<a\thref=javascript:x>y</a>",
    ]

    def headline(self, source):
        write(self.plans, "x/plan.json", {"headline": source})
        plans = serve.load_plans()
        page = serve.render_plan(plans[0], plans, "")
        return re.search(r"<div class='headline-box'>(.*?)</div></div>", page, re.S).group(1)

    def why(self, source):
        self.state_file("audits/a.json", {"id": "a", "title": "A", "why": source})
        page = serve.render_audit(serve.load_audits()[0], "")
        return re.search(r"<div class='alert alert-info'>(.*?)</div>\n  <div class='anno-content'", page, re.S).group(1)

    def test_hostile_markup_is_rebuilt_from_the_allowlist(self):
        cases = self.HOSTILE + [(f'<a href="{u}">x</a>', "<a>x</a>") for u in self.HOSTILE_URLS]
        cases += [(f"<a href='{u}'>x</a>", "<a>x</a>") for u in self.HOSTILE_URLS if "'" not in u]
        for render in (self.headline, self.why):
            for source, expected in cases:
                with self.subTest(field=render.__name__, source=source):
                    self.assertEqual(render(source), expected)

    def test_tricky_markup_comes_out_safe(self):
        for render in (self.headline, self.why):
            for source in self.TRICKY:
                with self.subTest(field=render.__name__, source=source):
                    out = render(source)
                    self.assertIsNone(inline_html_problem(out), out)
                    self.assertNotIn("alert(1)<", out)

    def test_page_anchors_cannot_be_claimed(self):
        write(self.plans, "x/plan.json", {"headline": '<p id="doc-0">a</p><a id="h-0-0" name="prev-0">b</a>',
                                          "docs": ["a.md"]})
        write(self.plans, "x/a.md", "# Heading\n\nbody\n")
        plans = serve.load_plans()
        page = serve.render_plan(plans[0], plans, "")
        for anchor in ("doc-0", "h-0-0", "prev-0"):
            with self.subTest(anchor=anchor):
                self.assertLessEqual(len(re.findall(rf"\b(?:id|name)='?\"?{anchor}\b", page)), 1)

    def test_an_unknown_audit_status_is_escaped(self):
        self.state_file("audits/a.json", {"id": "a", "title": "A", "findings": [
            {"file": "f", "status": "<img src=x onerror=alert(1)>"}, {"file": "g", "status": 7}]})
        page = serve.render_audit(serve.load_audits()[0], "")
        self.assertNotIn("<img", page)
        self.assertIn("<span class='badge badge-bug'>&lt;img src=x onerror=alert(1)&gt;</span>", page)
        self.assertIn("<span class='badge badge-bug'>7</span>", page)

    def test_an_audit_reference_links_only_to_an_allowed_scheme(self):
        refs = [u for u in self.HOSTILE_URLS if "&" not in u]  # a JSON string is not HTML-decoded
        allowed = ["https://example.com/a?b=1&c=2", "http://x", "mailto:a@b", "docs/x.md#l3", "#top"]
        self.state_file("audits/a.json", {"id": "a", "title": "A", "findings": [
            {"file": f"f{n}", "ref": u} for n, u in enumerate(refs + allowed)]})
        page = serve.render_audit(serve.load_audits()[0], "")
        links = re.findall(r"<span class='ac-ref'><a href='([^']*)' target='_blank' rel='noopener'>", page)
        self.assertEqual(links, [html.escape(u) for u in allowed])
        for u in refs:
            with self.subTest(ref=u):
                self.assertIn(f"<span class='ac-ref'>reference: {html.escape(u)}</span>", page)

    def test_supported_formatting_renders_unchanged(self):
        goldens = [
            "Plain text with an &amp; and &lt;angle&gt; brackets, “quotes”, \"straight\" ones and don't.",
            "Uses <code>hex</code> colours and <b>no git branch</b>, <strong>strong</strong>, "
            "<em>em</em> and <i>i</i>.",
            "<code>nohup … &amp; disown</code> died; <code>launchctl submit</code> did not.",
            "<p>One paragraph.</p><p>Two<br>lines.</p>",
            "<ul><li>one <code>x</code></li><li>two</li></ul><ol><li>first</li></ol>",
            '<a href="https://example.com/a?b=1&amp;c=2">abs</a> <a href="/plan/x">root</a> '
            '<a href="docs/a.md">rel</a> <a href="#doc-0">frag</a> <a href="mailto:me@x.test">mail</a>',
        ]
        for name in ("api-versioning", "dark-mode", "rate-limiting"):
            with open(os.path.join(EXAMPLES, "plans", name, "plan.json"), encoding="utf-8") as fh:
                goldens.append(json.load(fh)["headline"])
        with open(os.path.join(EXAMPLES, "audits", "operator-precedence-sweep.json"), encoding="utf-8") as fh:
            goldens.append(json.load(fh)["why"])
        for render in (self.headline, self.why):
            for source in goldens:
                with self.subTest(field=render.__name__, source=source):
                    self.assertEqual(render(source), source)

    def test_equivalent_markup_is_normalised(self):
        for source, expected in (("<B>x</B><br/><BR>", "<b>x</b><br><br>"),
                                 ("<a href=https://x.test/?a=1&b=2>l</a>", '<a href="https://x.test/?a=1&amp;b=2">l</a>'),
                                 ("&#60;b&#62; &nbsp;", "&lt;b&gt; \xa0"),
                                 ("<p>a</p></p>", "<p>a</p>")):
            with self.subTest(source=source):
                self.assertEqual(serve.sanitise_html(source), expected)

    # (href as written, what a browser decodes it to): a legacy reference with no ";"
    # stays as written in an attribute when "=", a letter or a digit follows it
    HREFS = [
        ("/search?q=x&copy=1", "/search?q=x&copy=1"), ("/s?a&notify=1", "/s?a&notify=1"),
        ("/s?a&times=2", "/s?a&times=2"), ("/s?&copyright", "/s?&copyright"),
        ("/s?&ampx;", "/s?&ampx;"), ("/s?a&amp;b", "/s?a&b"), ("/s?a&lt", "/s?a<"),
        ("/s?a&copy-x", "/s?a\u00a9-x"), ("/s?&#65;", "/s?A"), ("/s?&#65", "/s?A"),
        ("/s?&#x41;", "/s?A"), ("/s?&#x41", "/s?A"), ("/s?&#128;x", "/s?\u20acx"),
        ("/s?&#0;", "/s?\ufffd"),
        # only an ASCII letter or digit keeps a legacy name as written
        ("/?&copy\u00e9", "/?\u00a9\u00e9"), ("/?&copy\u0662", "/?\u00a9\u0662"),
        # a browser keeps the controls and noncharacters html.unescape drops
        ("/a&#1;b", "/a\x01b"), ("/a&#x7F;b", "/a\x7fb"), ("/a&#xFDD0;b", "/a\ufdd0b"),
        ("/a&#x81;b", "/a\x81b"), ("/a&#x9F;b", "/a\u0178b"), ("/a&#xD800;b", "/a\ufffdb"),
        ("/a&#x110000;b", "/a\ufffdb"), ("/a&#x0000000041;b", "/aAb"),
    ]

    def test_link_destinations_decode_as_a_browser_reads_them(self):
        cases = [(f"<a href='/a\"b'>x</a>", '/a"b')]
        for raw, decoded in self.HREFS:
            cases += [(f"<a href='{raw}'>x</a>", decoded), (f'<a href="{raw}">x</a>', decoded),
                      (f"<a href={raw}>x</a>", decoded)]
        for render in (self.headline, self.why):
            for source, decoded in cases:
                with self.subTest(field=render.__name__, source=source):
                    self.assertEqual(render(source), f'<a href="{html.escape(decoded)}">x</a>')

    def test_a_numeric_reference_in_a_link_decodes_by_the_html_table(self):
        # html.unescape holds the HTML standard's table and gives "" only where a
        # browser keeps the number as it is
        decode = lambda ref: sys.modules["prh.markdown"]._CHARREF.sub(sys.modules["prh.markdown"]._attr_charref, ref)
        planes = [p * 0x10000 + low for p in range(17) for low in (0xFFFE, 0xFFFF)]
        for n in list(range(0x10000)) + planes + [0x10FFFF, 0x110000, 10 ** 12]:
            want = html.unescape(f"&#{n};") or chr(n)
            for ref in (f"&#{n};", f"&#x{n:X}", f"&#x000{n:x};"):
                if decode(ref) != want:
                    self.fail(f"{ref}: {decode(ref)!r}, not {want!r}")

    def test_a_link_without_the_parser_patterns_keeps_only_its_text(self):
        # the href is read with two undocumented html.parser names; a Python without
        # them still renders the page, each link as its text alone
        for name in ("_TAGFIND", "_ATTRFIND"):
            with self.subTest(name=name), mock.patch.object(sys.modules["prh.markdown"], name, None):
                for render in (self.headline, self.why):
                    self.assertEqual(render('<b>ok</b> <a href="/one">x</a>'), "<b>ok</b> <a>x</a>")

    def test_an_overlong_character_reference_renders_safely(self):
        # Python 3.11 and later refuse to convert an integer this long
        ref = "&#" + "9" * 5000 + ";"
        for render in (self.headline, self.why):
            for source in (ref, f"<b>{ref}</b>", f'<a href="/{ref}">x</a>'):
                with self.subTest(field=render.__name__, source=source[:20]):
                    self.assertIsNone(inline_html_problem(render(source)))

    def test_deep_nesting_takes_linear_work(self):
        markdown = sys.modules["prh.markdown"]

        def comparisons(n):
            count = 0

            class Tag(str):
                def __eq__(self, other):
                    nonlocal count
                    count += 1
                    return super().__eq__(other)

                __hash__ = str.__hash__

            class MeasuringHtml(markdown._InlineHtml):
                def handle_starttag(self, tag, attrs):
                    super().handle_starttag(Tag(tag), attrs)

            # The mismatched end tags would scan the open and skipped stacks
            # in full if their membership checks stopped using tag counts.
            source = "<li>" * n + "</i>" * n + "<svg>" * n + "</math>" * n
            with mock.patch.object(markdown, "_InlineHtml", MeasuringHtml):
                serve.sanitise_html(source)
            return count

        # four times the input: about 4 times the work when linear, 16 when quadratic
        small = comparisons(200)
        self.assertGreater(small, 0)
        ratio = comparisons(800) / small
        self.assertLess(ratio, 8, f"{ratio:.1f} times as many comparisons for 4 times the input")

    def test_fuzzed_tag_soup_is_always_safe_and_well_formed(self):
        rng = random.Random(20261208)
        pieces = ["<", ">", "</", "/>", "<!--", "-->", "<!", "<![CDATA[", "]]>", "<?", "<![", "=", '"', "'",
                  " ", "\t", "\n", "&", "&#", "&#x", ";", "9", "x", "a", "b", "p", "br", "li", "ul", "code",
                  "script", "style", "svg", "math", "title", "textarea", "noscript", "template", "iframe",
                  "img", "div", "href", "id", "onerror", "style", "javascript:", "java&#x09;script:",
                  "&#106;avascript:", "data:", "vbscript:", "https://a.test", "#doc-0", "mailto:", "alert(1)",
                  "<a href=", "<p id=", "<b>", "</b>", "<script>", "</script>", "<svg>", "</svg>"]
        cases = ["".join(rng.choice(pieces) for _ in range(rng.randint(1, 30))) for _ in range(6000)]
        self.assertEqual(render_in_child(cases, "sanitise_html"), [])  # always returns, quickly
        for source in cases:
            out = serve.sanitise_html(source)
            self.assertIsNone(inline_html_problem(out), (source, out))


# ─── SVG sanitiser ───────────────────────────────────────────────────────────

class SvgSanitiser(unittest.TestCase):
    NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'

    def wrap(self, inner):
        return f"<svg {self.NS}>{inner}</svg>"

    def clean(self, inner):
        source = self.wrap(inner)
        prefix = "svg" + hashlib.sha1(source.encode("utf-8")).hexdigest()[:8] + "-"
        out = serve.sanitise_svg(source)
        head = '<svg xmlns="http://www.w3.org/2000/svg"'
        self.assertTrue(out.startswith(head), out)
        body = "" if out == head + " />" else out[len(head) + 1:-len("</svg>")]
        return body.replace(prefix, "P-")

    def test_allowlist_round_trip(self):
        self.assertEqual(
            self.clean('<title>T</title><g transform="scale(2)" onclick="x()" data-k="v">'
                       '<rect width="1" height="2" fill="red"/><script>bad()</script>kept'
                       '<foreignObject><p>no</p></foreignObject>'
                       '<a href="https://example.com"><circle r="1"/></a></g>'),
            '<title>T</title><g transform="scale(2)"><rect width="1" height="2" fill="red" />kept</g>')

    def test_ids_are_prefixed_and_references_rewritten(self):
        self.assertEqual(
            self.clean('<linearGradient id="g"/><title id="t">n</title>'
                       '<rect fill="url(#g)" style="stroke: url(\'#g\')" aria-labelledby="t gone"/>'
                       '<use href="#g"/><use xlink:href="#g"/>'),
            '<linearGradient id="P-g" /><title id="P-t">n</title>'
            '<rect fill="url(#P-g)" style="stroke: url(#P-g)" aria-labelledby="P-t" />'
            '<use href="#P-g" /><use href="#P-g" />')

    def test_external_references_are_dropped(self):
        self.assertEqual(
            self.clean('<use href="https://evil.example/x.svg#a"/><use xlink:href="#missing"/>'
                       '<rect fill="url(https://evil.example/#a)" stroke="url(#missing)" r="1"/>'
                       '<image href="https://evil.example/x.png"/>'),
            '<use /><use /><rect r="1" />')

    def test_styling_the_allowlist_would_strip_is_refused(self):
        for inner in ("<style>rect{fill:red}</style><rect/>",
                      '<rect class="a"/>',
                      '<rect style="position:fixed"/>',
                      '<rect style="fill:red; width:100%"/>',
                      '<svg:style xmlns:svg="http://www.w3.org/2000/svg">rect{}</svg:style>',
                      '<h:style xmlns:h="http://www.w3.org/1999/xhtml">rect{}</h:style>'):
            with self.subTest(inner=inner):
                self.assertEqual(serve.sanitise_svg(self.wrap(inner)), "")

    def test_dropped_elements_text_takes_linear_work(self):
        markdown = sys.modules["prh.markdown"]

        def copied(n):
            count = 0

            class Tail(str):  # counts the characters each concatenation with it copies
                def __add__(self, other):
                    nonlocal count
                    count += len(self) + len(other)
                    return str(self) + str(other)

                def __radd__(self, other):
                    nonlocal count
                    count += len(other) + len(self)
                    return str(other) + str(self)

            root = markdown.ET.Element("svg")
            root.text = Tail("t")
            for k in range(n):
                markdown.ET.SubElement(root, "rect" if k == n // 2 else "style").tail = Tail("x")
            out = markdown._clean_svg_element(root, "svg", set(), "p-")
            self.assertEqual(len(out.text) + len(out[0].tail), n + 1)
            return count

        # four times the input copies about 4 times the text when linear, 16 when quadratic
        small = copied(200)
        self.assertLess(copied(800), 8 * max(small, 200))

    def test_drop_style_drops_style_elements_and_their_css_only(self):
        for inner in ("<style>rect{fill:red}</style><rect/>",
                      '<svg:style xmlns:svg="http://www.w3.org/2000/svg">rect{}</svg:style><rect/>',
                      '<h:style xmlns:h="http://www.w3.org/1999/xhtml">rect{}</h:style><rect/>',
                      "<g><style>@import url(https://evil.example/x.css);</style></g><rect/>"):
            with self.subTest(inner=inner):
                out = serve.sanitise_svg(self.wrap(inner), drop_style=True)
                self.assertTrue(out.startswith('<svg xmlns="http://www.w3.org/2000/svg">'), out)
                self.assertTrue(out.endswith("<rect /></svg>"), out)
                self.assertNotIn("style", out)
                self.assertNotIn("{", out)
        # the rest of the allowlist holds: class and other inline CSS are still refused
        for inner in ('<style>.a{}</style><rect class="a"/>', '<rect style="position:fixed"/>'):
            with self.subTest(inner=inner):
                self.assertEqual(serve.sanitise_svg(self.wrap(inner), drop_style=True), "")

    def test_namespaced_prefix_root_is_rebuilt_without_prefix(self):
        out = serve.sanitise_svg('<s:svg xmlns:s="http://www.w3.org/2000/svg">'
                                 '<s:rect style="fill:red"/></s:svg>')
        self.assertEqual(out, '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:red" /></svg>')

    def test_doctype_entity_and_non_svg_are_refused(self):
        for source in ('<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>',
                       '<!doctype svg [<!ENTITY a "b">]><svg>&a;</svg>',
                       '<!ENTITY a "b"><svg/>',
                       "<html/>", "<svg><unclosed></svg>"):
            with self.subTest(source=source):
                self.assertEqual(serve.sanitise_svg(source), "")


# ─── state ───────────────────────────────────────────────────────────────────

class StateRoundTrips(ProjectCase):
    def setUp(self):
        super().setUp()
        write(self.plans, "x/plan.json", {"title": "X", "decisions": [
            {"id": "d1", "q": "Which?", "options": [{"v": "a", "label": "A"}]}]})

    def index(self):
        return serve.render_index(serve.load_plans(), "")

    def test_feedback_with_decision_notes(self):
        review = {"planId": "x", "verdict": "hold", "decisions": {"d1": "a"},
                  "decisionNotes": {"d1": "because <reasons>"}}
        write(serve.feedback_dir(), "x.json", review)
        self.assertEqual(serve.get_feedback("x"), review)
        plans = serve.load_plans()
        self.assertIn("because &lt;reasons&gt;</textarea>", serve.render_plan(plans[0], plans, ""))

    def test_seeded_not_started_does_not_hide_a_verdict(self):
        self.state_file("progress.json", {"x": {"state": "not_started"}})
        write(serve.feedback_dir(), "x.json", {"planId": "x", "verdict": "approve"})
        self.assertIn("chip chip-approve", self.index())
        serve.apply_verdict_to_progress("x", "approve")
        self.assertEqual(serve.get_progress()["x"], {
            "state": "approve", "verdict": "approve", "label": "Approve", "done": [], "remaining": []})
        self.assertIn("chip chip-approve", self.index())

    def test_implementation_states_win_over_a_verdict(self):
        for state in ("in_progress", "ready_to_ship", "blocked", "done", "done_merged"):
            with self.subTest(state=state):
                self.state_file("progress.json", {"x": {"state": state, "done": ["one"]}})
                write(serve.feedback_dir(), "x.json", {"planId": "x", "verdict": "reject"})
                serve.apply_verdict_to_progress("x", "reject")
                self.assertEqual(serve.get_progress()["x"],
                                 {"state": state, "done": ["one"], "verdict": "reject"})
                self.assertNotIn("chip chip-reject", self.index())

    def test_ready_to_ship_and_blocked_keep_their_badge_and_label(self):
        write(serve.feedback_dir(), "x.json", {"planId": "x", "verdict": "approve"})
        # "Approve" is what the review mirror leaves behind when only the state is changed
        for state, label, shown in (("ready_to_ship", "PR #7 green", "PR #7 green"), ("blocked", None, "blocked"),
                                    ("blocked", "Approve", "blocked"), ("blocked", 7, "7")):
            with self.subTest(state=state, label=label):
                self.state_file("progress.json", {"x": {"state": state, **({"label": label} if label else {})}})
                badge = f"<span class='chip chip-none'>{shown}</span>"
                page = self.index()
                self.assertIn(badge, page)
                self.assertIn("data-s='progress'>", page)
                plans = serve.load_plans()
                self.assertIn(f"Implementation progress {badge}", serve.render_plan(plans[0], plans, ""))
        # planned is not implementation: the verdict stays in front of it
        self.state_file("progress.json", {"x": {"state": "planned"}})
        self.assertIn("chip chip-approve", self.index())

    def test_annotations_edit_and_remove(self):
        path = serve.annotation_path("x")
        write(self.root, path, jsonl({"id": "fb_1", "srckey": "x", "text": "one"}, "not json",
                                     {"id": "fb_2", "srckey": "x", "text": "two"}))
        self.assertEqual(serve.edit_annotation("x", "fb_1", "changed"), 1)
        self.assertEqual([n["text"] for n in serve.load_annotations("x")], ["changed", "two"])
        self.assertIn("edited_ts", serve.load_annotations("x")[0])
        self.assertEqual(serve.remove_annotation("x", "fb_2"), 1)
        self.assertEqual(serve.remove_annotation("x", "fb_2"), 0)
        self.assertEqual([n["id"] for n in serve.load_annotations("x")], ["fb_1"])
        self.assertIn("not json\n", read(path))

    def test_cut_add_without_client_id_skips_duplicate_lookup(self):
        state = sys.modules["prh.state"]
        cut = {"op": "add", "id": "c1", "srckey": "x", "text": "one", "cid": "first"}
        state._append_removed_event("x", cut)
        with mock.patch.object(state, "_open_jsonl", wraps=state._open_jsonl) as open_log:
            saved = state._append_removed_event("x", dict(cut, id="c2", cid=""))
            open_log.assert_not_called()
        self.assertNotIn("cid", saved)
        self.assertEqual([c["id"] for c in state.load_removed("x")], ["c1", "c2"])

    def test_cuts_add_edit_undo_and_replay(self):
        for key in ("x", "team/leaf"):
            with self.subTest(key=key):
                for cut in ("c1", "c2"):
                    serve._append_removed_event(key, {"op": "add", "id": cut, "srckey": key, "text": cut})
                serve._append_removed_event(key, {"op": "edit", "id": "c2", "reason": "why"})
                self.assertEqual([(c["id"], c["reason"]) for c in serve.load_removed(key)],
                                 [("c1", ""), ("c2", "why")])
                serve._append_removed_event(key, {"op": "remove", "id": "c1"})
                self.assertEqual([c["id"] for c in serve.load_removed(key)], ["c2"])
                serve._append_removed_event(key, {"op": "add", "id": "c1", "srckey": key, "text": "again"})
                self.assertEqual([c["text"] for c in serve.load_removed(key)], ["c2", "again"])
                with open(serve.removed_path(key), encoding="utf-8") as fh:
                    self.assertEqual(len(fh.readlines()), 5)

    def test_a_record_cut_short_never_swallows_the_next(self):
        # a crash or a full disk can leave the last record without its newline, or
        # half written; the next append still starts a line of its own
        note = lambda n: json.dumps({"id": f"fb_{n}", "srckey": "x", "text": str(n)})
        cut = lambda n: json.dumps({"op": "add", "id": f"c{n}", "srckey": "x", "text": str(n)})
        for make, path, append, load in (
                (note, serve.annotation_path("x"), lambda n: sys.modules["prh.state"].append_annotation("x", json.loads(note(n))),
                 lambda: [n["text"] for n in serve.load_annotations("x")]),
                (cut, serve.removed_path("x"), lambda n: serve._append_removed_event("x", json.loads(cut(n))),
                 lambda: [c["text"] for c in serve.load_removed("x")])):
            for tail, kept in ((make(1), ["1"]), (make(1)[:14], [])):
                with self.subTest(path=os.path.basename(os.path.dirname(path)), tail=tail):
                    write(self.root, path, make(0) + "\n" + tail)
                    append(2)
                    append(3)
                    self.assertEqual(load(), ["0"] + kept + ["2", "3"])
                    self.assertTrue(read(path).endswith("\n"))

    def test_corrupt_lines_are_skipped_and_the_records_after_them_kept(self):
        note = lambda n: json.dumps({"id": f"fb_{n}", "srckey": "x", "text": str(n)})
        cut = lambda n: json.dumps({"op": "add", "id": f"c{n}", "srckey": "x", "text": str(n)})
        for make, path, load in ((note, serve.annotation_path("x"), lambda: serve.load_annotations("x")),
                                 (cut, serve.removed_path("x"), lambda: serve.load_removed("x"))):
            with self.subTest(path=path):
                write(self.root, path, "\n".join([
                    make(1), make(9)[:12], "\0\0\0\0", make(8) + make(7), "", "}{",
                    "null", "5", "[1]", '"s"', make(2)]) + "\n")
                self.assertEqual([r["text"] for r in load()], ["1", "2"])

    def test_the_cut_replay_skips_ids_it_cannot_use(self):
        # over random logs with junk lines and list or object ids, the replay never
        # raises and lists exactly the usable ids an add left live
        rng = random.Random(19)
        ids = ["a", "b", "", None, 7, ["a"], {"a": 1}]
        path = serve.removed_path("x")
        for _ in range(500):
            events = [{"op": rng.choice(["add", "remove", "edit"]), "id": rng.choice(ids),
                       "cid": rng.choice(["x", "y", None, [], {}]), "srckey": "x", "text": "t"}
                      for _ in range(rng.randrange(10))]
            events = [e if rng.random() < 0.8 else rng.choice(["null", "[1]", "{"]) for e in events]
            write(self.root, path, "".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in events))
            live = []
            for e in (e for e in events if isinstance(e, dict)):
                if e["id"] in ("a", "b", 7) and e["op"] in ("add", "remove") and e["id"] in live:
                    live.remove(e["id"])
                if e["id"] in ("a", "b", 7) and e["op"] == "add":
                    live.append(e["id"])
            self.assertEqual(sorted(map(str, (c["id"] for c in serve.load_removed("x")))), sorted(map(str, live)))

    def test_legacy_bare_id_state_loads_unchanged(self):
        review = {"verdict": "approve", "notes": "old"}  # no planId, no decisionNotes
        self.state_file("feedback/x.json", review)
        note = {"ts": "2026-01-01 00:00:00", "kind": "selection", "text": "n", "selection": "s"}
        self.state_file("annotations/x.jsonl", jsonl(note))
        self.state_file("annotations-removed/x.jsonl",
                        jsonl({"op": "add", "id": "c1", "text": "cut"}, {"op": "edit", "id": "c1", "reason": "r"}))
        self.state_file("progress.json", {"x": {"state": "done"}})
        self.assertEqual(serve.get_feedback("x"), review)
        digest = hashlib.sha1("2026-01-01 00:00:00|selection|n|s|".encode()).hexdigest()[:12]
        self.assertEqual(serve.load_annotations("x"), [dict(note, id="f_" + digest)])
        self.assertEqual([(c["text"], c["reason"]) for c in serve.load_removed("x")], [("cut", "r")])
        self.assertEqual(serve.get_progress(), {"x": {"state": "done"}})
        self.assertEqual(serve.remove_annotation("x", "f_" + digest), 1)

    def test_legacy_flattened_feedback_is_a_filtered_fallback(self):
        review = {"planId": "a/leaf", "verdict": "approve"}
        self.state_file("feedback/a_leaf.json", review)
        self.assertEqual(serve.get_feedback("a/leaf"), review)
        self.assertIsNone(serve.get_feedback("a_leaf"))
        self.assertIsNone(serve.get_feedback("a_leaf/x"))
        self.state_file("feedback/b_leaf.json", {"planId": "b_leaf", "verdict": "hold"})
        self.assertIsNone(serve.get_feedback("b/leaf"))
        # the bare plan taking over the shared filename first moves the nested review
        serve.preserve_shared_feedback("a_leaf")
        write(serve.feedback_dir(), "a_leaf.json", {"planId": "a_leaf", "verdict": "reject"})
        self.assertEqual(serve.get_feedback("a/leaf"), review)

    def test_legacy_flattened_logs_are_filtered_by_owner(self):
        self.state_file("annotations/a_leaf.jsonl", jsonl(
            {"id": "n", "srckey": "a/leaf"}, {"id": "b", "srckey": "a_leaf"}, {"id": "u"}))
        self.state_file("annotations-removed/a_leaf.jsonl", jsonl(
            {"op": "add", "id": "c1", "srckey": "a/leaf", "text": "nested"},
            {"op": "add", "id": "c2", "srckey": "a_leaf", "text": "bare"},
            {"op": "edit", "id": "c1", "reason": "nested reason"},
            {"op": "remove", "id": "c2"}))
        self.assertEqual([n["id"] for n in serve.load_annotations("a/leaf")], ["n"])
        self.assertEqual([n["id"] for n in serve.load_annotations("a_leaf")], ["b", "u"])
        self.assertEqual([(c["id"], c["reason"]) for c in serve.load_removed("a/leaf")],
                         [("c1", "nested reason")])
        self.assertEqual(serve.load_removed("a_leaf"), [])
        # the first write under the new name carries only this plan's records across
        serve._append_removed_event("a/leaf", {"op": "add", "id": "c3", "srckey": "a/leaf", "text": "new"})
        self.assertEqual([c["id"] for c in serve.load_removed("a/leaf")], ["c1", "c3"])
        self.assertNotIn('"bare"', read(serve.removed_path("a/leaf")))
        self.assertEqual(serve.remove_annotation("a/leaf", "b"), 0)
        self.assertEqual(serve.remove_annotation("a/leaf", "n"), 1)
        self.assertEqual(serve.load_annotations("a/leaf"), [])
        self.assertEqual([n["id"] for n in serve.load_annotations("a_leaf")], ["b", "u"])

    def test_colliding_cut_ids_in_a_legacy_log_stay_with_their_owner(self):
        bare = {"op": "add", "id": "c", "srckey": "a_leaf", "text": "bare", "reason": "b"}
        nested = {"op": "add", "id": "c", "srckey": "a/leaf", "text": "nested", "reason": "n"}

        def cuts(key):
            return [(c["text"], c["reason"]) for c in serve.load_removed(key)]

        for order in ((bare, nested), (nested, bare)):
            with self.subTest(first=order[0]["text"]):
                shutil.rmtree(self.state, True)
                self.state_file("annotations-removed/a_leaf.jsonl", jsonl(*order))
                serve._append_removed_event("a_leaf", {"op": "edit", "id": "c", "reason": "changed"})
                self.assertEqual(cuts("a_leaf"), [("bare", "changed")])
                self.assertEqual(cuts("a/leaf"), [("nested", "n")])
                serve._append_removed_event("a_leaf", {"op": "remove", "id": "c"})
                self.assertEqual(cuts("a_leaf"), [])
                self.assertEqual(cuts("a/leaf"), [("nested", "n")])

    def test_ownerless_cut_events_follow_the_preceding_add(self):
        def add(key):
            return {"op": "add", "id": "c", "srckey": key, "text": key}

        def edit(reason):
            return {"op": "edit", "id": "c", "reason": reason}

        for first, second in (("a_leaf", "a/leaf"), ("a/leaf", "a_leaf")):
            with self.subTest(first=first):
                self.state_file("annotations-removed/a_leaf.jsonl", jsonl(
                    add(first), edit("one"), add(second), edit("two")))
                self.assertEqual([c["reason"] for c in serve.load_removed(first)], ["one"])
                self.assertEqual([c["reason"] for c in serve.load_removed(second)], ["two"])
                self.state_file("annotations-removed/a_leaf.jsonl", jsonl(
                    add(first), {"op": "remove", "id": "c"}, add(second)))
                self.assertEqual(serve.load_removed(first), [])
                self.assertEqual([c["text"] for c in serve.load_removed(second)], [second])

    def test_colliding_note_ids_in_a_legacy_log_stay_with_their_owner(self):
        # notes are rewritten in place, record by record, so there is no event to attribute
        self.state_file("annotations/a_leaf.jsonl", jsonl(
            {"id": "n", "srckey": "a_leaf", "text": "bare"},
            {"id": "n", "srckey": "a/leaf", "text": "nested"}))
        self.assertEqual(serve.edit_annotation("a_leaf", "n", "changed"), 1)
        self.assertEqual(serve.remove_annotation("a_leaf", "n"), 1)
        self.assertEqual([n["text"] for n in serve.load_annotations("a/leaf")], ["nested"])

    def write_lines(self, path, *lines):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"".join((l if isinstance(l, bytes) else l.encode("utf-8")) + b"\n" for l in lines))
        return path

    def raw(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def test_an_undecodable_line_is_skipped_and_kept_byte_for_byte(self):
        state = sys.modules["prh.state"]
        note = lambda i: json.dumps({"id": i, "srckey": "x", "text": i})
        cut = lambda i: json.dumps({"op": "add", "id": i, "srckey": "x", "text": i})
        path = self.write_lines(serve.annotation_path("x"), note("n1"), BAD_LINE, note("n2"))
        self.assertEqual([n["id"] for n in serve.load_annotations("x")], ["n1", "n2"])
        self.assertEqual(serve.edit_annotation("x", "n1", "changed"), 1)
        self.assertEqual(serve.remove_annotation("x", "n2"), 1)
        state.append_annotation("x", {"id": "n3", "srckey": "x", "text": "n3"}, "c" * 24)
        self.assertEqual([n["text"] for n in serve.load_annotations("x")], ["changed", "n3"])
        nl = os.linesep.encode()  # a rewrite writes the platform's line end, as at 6a9f9af
        self.assertIn(nl + BAD_LINE + nl, self.raw(path))

        path = self.write_lines(serve.removed_path("x"), cut("c1"), BAD_LINE)
        serve._append_removed_event("x", {"op": "add", "id": "c2", "srckey": "x", "text": "c2", "cid": "k"})
        serve._append_removed_event("x", {"op": "edit", "id": "c1", "reason": "why"})
        self.assertEqual([(c["id"], c["reason"]) for c in serve.load_removed("x")], [("c1", "why"), ("c2", "")])
        self.assertIn(b"\n" + BAD_LINE + b"\n", self.raw(path))

    def test_cr_and_crlf_line_ends_are_read_as_at_base(self):
        # universal newlines, as at 6a9f9af: a lone CR or a CRLF ends a line
        state = sys.modules["prh.state"]
        for end in (b"\r", b"\r\n"):
            for key, name in (("x", "x"), ("a/leaf", "a_leaf")):  # a nested key reads the flattened log
                with self.subTest(end=end, key=key):
                    shutil.rmtree(self.state, True)
                    for folder, recs in (
                            ("annotations", ({"id": "n1", "srckey": key, "text": "one", "cids": ["note"]},
                                             {"id": "n2", "srckey": key, "text": "two"})),
                            ("annotations-removed", ({"op": "add", "id": "c1", "srckey": key, "text": "one", "cid": "cut"},
                                                     {"op": "add", "id": "c2", "srckey": key, "text": "two"}))):
                        os.makedirs(os.path.join(self.state, folder))
                        with open(os.path.join(self.state, folder, name + ".jsonl"), "wb") as fh:
                            fh.write(b"".join(json.dumps(r).encode() + end for r in recs))
                    if key != "x":  # the bare page cannot undo the nested page's cut
                        self.assertIsNone(serve._append_removed_event(name, {"op": "remove", "id": "c1"}))
                    self.assertEqual([n["id"] for n in serve.load_annotations(key)], ["n1", "n2"])
                    self.assertEqual([c["id"] for c in serve.load_removed(key)], ["c1", "c2"])
                    self.assertEqual(state.append_annotation(key, {"id": "new", "srckey": key, "text": "x"}, "note")["id"], "n1")
                    self.assertEqual(serve._append_removed_event(
                        key, {"op": "add", "id": "new", "srckey": key, "text": "x", "cid": "cut"})["id"], "c1")
                    self.assertEqual(serve.edit_annotation(key, "n1", "edited"), 1)
                    self.assertEqual(serve.remove_annotation(key, "n2"), 1)
                    self.assertIsNotNone(serve._append_removed_event(key, {"op": "remove", "id": "c2"}))
                    self.assertEqual([n["text"] for n in serve.load_annotations(key)], ["edited"])
                    self.assertEqual([c["id"] for c in serve.load_removed(key)], ["c1"])

    def test_a_rewrite_ends_every_line_with_a_newline(self):
        # A rewrite keeps the content of a line it cannot read byte for byte. Line
        # ends become the platform's ("\n", or "\r\n" on Windows), as at 6a9f9af,
        # and a last line without one gets one.
        note = lambda i: json.dumps({"id": i, "srckey": "x", "text": i}).encode()
        path = serve.annotation_path("x")
        os.makedirs(os.path.dirname(path))  # a path is only a path: no reader makes a folder
        with open(path, "wb") as fh:
            fh.write(note("n1") + b"\r\n" + note("n2") + b"\r" + BAD_LINE)
        self.assertEqual(serve.edit_annotation("x", "n1", "changed"), 1)
        self.assertEqual(self.raw(path).split(os.linesep.encode())[1:], [note("n2"), BAD_LINE, b""])

    def test_the_depth_cut_off_counts_containers_only(self):
        # 99 arrays and objects in all, the record itself included, are a record to
        # every reader whatever the innermost one holds; 100 are a record to none
        state = sys.modules["prh.state"]
        cases = [(f"d{n}{'s' if leaf else 'e'}", n, leaf) for n in (99, 100) for leaf in ("0", "")]

        def rec(i, n, leaf):
            return '{"id": "%s", "op": "add", "srckey": "x", "text": "t", "cid": "k_%s", "cids": ["k_%s"], "x": %s}' % (
                i, i, i, "[" * (n - 1) + leaf + "]" * (n - 1))

        for folder in ("annotations", "annotations-removed"):
            self.write_lines(os.path.join(self.state, folder, "x.jsonl"), *(rec(*c) for c in cases))
        self.assertEqual([c["id"] for c in serve.load_removed("x")], ["d99s", "d99e"])
        self.assertEqual([n["id"] for n in serve.load_annotations("x")], ["d99s", "d99e"])
        for i, n, leaf in cases:
            with self.subTest(id=i):
                again = dict(json.loads(rec(i, n, leaf)), id="new")
                stored = "new" if n == 100 else i  # a retry of a line that is no record is saved anew
                self.assertEqual(serve._append_removed_event("x", again)["id"], stored)
                self.assertEqual(state.append_annotation("x", again, "k_" + i)["id"], stored)
                write(serve.feedback_dir(), "x.json", json.loads(rec(i, n, leaf).replace('"id"', '"planId": "x", "y"')))
                self.assertEqual(serve.get_feedback("x") is None, n == 100)

    def test_a_legacy_log_with_an_undecodable_line_is_carried_over(self):
        # the nested key's own records move to its new file; the flattened file is left as it was
        state = sys.modules["prh.state"]
        own = {"op": "add", "id": "c1", "srckey": "a/leaf", "text": "c1"}
        bare = {"op": "add", "id": "b1", "srckey": "a_leaf", "text": "b1"}
        for folder, append, load in (
                ("annotations-removed", lambda: serve._append_removed_event(
                    "a/leaf", {"op": "add", "id": "c2", "srckey": "a/leaf", "text": "c2", "cid": "k"}),
                 serve.load_removed),
                ("annotations", lambda: state.append_annotation(
                    "a/leaf", {"id": "c2", "srckey": "a/leaf", "text": "c2"}, "k" * 24),
                 serve.load_annotations)):
            with self.subTest(folder=folder):
                legacy = self.write_lines(os.path.join(self.state, folder, "a_leaf.jsonl"),
                                          json.dumps(own), BAD_LINE, json.dumps(bare))
                before = self.raw(legacy)
                append()
                self.assertEqual([r["text"] for r in load("a/leaf")], ["c1", "c2"])
                self.assertEqual([r["text"] for r in load("a_leaf")], ["b1"])
                self.assertEqual(self.raw(legacy), before)

    def test_a_write_cut_short_leaves_the_old_state_whole(self):
        # a full disk part way through a carry-over or a rewrite: the legacy log or the
        # old file still serves its records, and no partial or temporary file is left
        state = sys.modules["prh.state"]
        real_open = open

        class HalfWritten:
            def __init__(self, fh):
                self.fh = fh

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.fh.close()

            def write(self, text):
                self.fh.write(text[:len(text) // 2])
                self.fh.flush()
                raise OSError(28, "No space left on device")

        def half_open(file, mode="r", *args, **kwargs):
            fh = real_open(file, mode, *args, **kwargs)
            return HalfWritten(fh) if "w" in mode or "x" in mode else fh

        own = {"op": "add", "id": "c1", "srckey": "a/leaf", "text": "c1"}
        for folder, name, call, load in (
                ("annotations-removed", "cut carry-over", lambda: serve._append_removed_event(
                    "a/leaf", {"op": "add", "id": "c2", "srckey": "a/leaf", "text": "c2"}), serve.load_removed),
                ("annotations", "note carry-over", lambda: state.append_annotation(
                    "a/leaf", {"id": "c2", "srckey": "a/leaf", "text": "c2"}), serve.load_annotations),
                ("annotations", "rewrite", lambda: serve.remove_annotation("a/leaf", "c1"), serve.load_annotations)):
            with self.subTest(name=name):
                shutil.rmtree(os.path.join(self.state, folder), True)
                self.write_lines(os.path.join(self.state, folder, "a_leaf.jsonl"), json.dumps(own))
                with mock.patch.object(state, "open", half_open, create=True), self.assertRaises(OSError):
                    call()
                self.assertEqual([r["text"] for r in load("a/leaf")], ["c1"])
                self.assertEqual(os.listdir(os.path.join(self.state, folder)), ["a_leaf.jsonl"])

    def test_an_add_is_saved_exactly_when_its_page_shows_it(self):
        # over page keys plain, unsafe, cut short and nested, each with a legacy log
        # under its safe name, and srckeys of every owner: an add that is not refused
        # shows on its page, and a refused one writes no note or cut file
        state = sys.modules["prh.state"]
        keys = ["x", "p_q", "p+q", "", "general", "y" * 121, "team/leaf", "team_leaf"]
        for key in keys:
            for srckey in [key, "", "other", "team/leaf", "p_q"]:
                with self.subTest(key=key, srckey=srckey):
                    shutil.rmtree(self.state, True)
                    for folder in ("annotations", "annotations-removed"):
                        self.write_lines(os.path.join(self.state, folder, state._safe_key(key) + ".jsonl"),
                                         json.dumps({"op": "add", "id": "old", "srckey": "", "text": "old"}))
                    before = {p: read(p) for p in glob.glob(os.path.join(self.state, "*", "*"))}
                    note = state.append_annotation(key, {"id": "n", "srckey": srckey, "text": "t"}, "c" * 24)
                    cut = serve._append_removed_event(key, {"op": "add", "id": "n", "srckey": srckey, "text": "t"})
                    shown = lambda load: "n" in [r["id"] for r in load(key)]
                    self.assertEqual(note is not None, shown(serve.load_annotations))
                    self.assertEqual(cut is not None, shown(serve.load_removed))
                    self.assertEqual(note is None, cut is None)
                    if note is None:
                        self.assertEqual({p: read(p) for p in glob.glob(os.path.join(self.state, "*", "*"))}, before)

    def test_a_folder_at_the_old_temporary_name_does_not_block_a_rewrite(self):
        state = sys.modules["prh.state"]
        path = serve.annotation_path("x")
        self.write_lines(path, json.dumps({"id": "n1", "srckey": "x", "text": "one"}))
        for blocked in (path, serve.feedback_file_path("x"), os.path.join(self.state, "hub-id")):
            os.makedirs(blocked + ".tmp")
        self.assertEqual(serve.edit_annotation("x", "n1", "changed"), 1)
        self.assertEqual([n["text"] for n in serve.load_annotations("x")], ["changed"])
        self.assertEqual(state.save_feedback("x", {"planId": "x", "verdict": "hold"})[0], True)
        self.assertEqual(serve.get_feedback("x")["verdict"], "hold")
        self.assertRegex(state.hub_id(), "^[0-9a-f]{16}$")

    def test_a_write_stopped_before_it_starts_leaves_nothing_behind(self):
        # an interrupt as the temporary file is made: the old file stands, and no
        # temporary file or open descriptor is left
        state = sys.modules["prh.state"]
        real_open = open
        path = self.write_lines(serve.annotation_path("x"), json.dumps({"id": "n1", "srckey": "x", "text": "one"}))
        before = self.raw(path)

        def interrupted(file, mode="r", *args, **kwargs):
            if "w" in mode or "x" in mode:
                raise KeyboardInterrupt()
            return real_open(file, mode, *args, **kwargs)

        fds = lambda: len(os.listdir("/dev/fd"))
        if not os.path.isdir("/dev/fd"):
            raise unittest.SkipTest("needs /dev/fd")
        open_before = fds()
        with mock.patch.object(state, "open", interrupted, create=True), self.assertRaises(KeyboardInterrupt):
            serve.edit_annotation("x", "n1", "changed")
        self.assertEqual(fds(), open_before)
        self.assertEqual(self.raw(path), before)
        self.assertEqual(os.listdir(os.path.dirname(path)), ["x.jsonl"])

    def test_a_rewrite_gives_the_mode_a_new_file_gets(self):
        # as at 60a802e: a rewritten log or review is not made owner-only
        probe = os.path.join(self.root, "probe")
        open(probe, "w").close()
        path = serve.annotation_path("x")
        self.write_lines(path, json.dumps({"id": "n1", "srckey": "x", "text": "one"}))
        self.assertEqual(serve.edit_annotation("x", "n1", "changed"), 1)
        self.assertEqual(sys.modules["prh.state"].save_feedback("x", {"planId": "x", "verdict": "hold"})[0], True)
        for p in (path, serve.feedback_file_path("x")):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), stat.S_IMODE(os.stat(probe).st_mode), p)

    def test_a_rewrite_keeps_the_mode_of_the_file_it_replaces(self):
        # as a4f3562's in-place writes did: under umask 022 a private review or log
        # stays private, and the temporary file is never made wider than the file
        state = sys.modules["prh.state"]
        path = self.write_lines(serve.annotation_path("x"), json.dumps({"id": "n1", "srckey": "x", "text": "one"}))
        review = serve.feedback_file_path("x")
        self.assertEqual(state.save_feedback("x", {"planId": "x", "verdict": "hold"})[0], True)
        self.addCleanup(os.umask, os.umask(0o022))
        for mode in (0o600, 0o640, 0o664):
            for p in (path, review):
                os.chmod(p, mode)
            with mock.patch("os.open", wraps=os.open) as made:
                self.assertEqual(serve.edit_annotation("x", "n1", "v%o" % mode), 1)
                self.assertEqual(state.save_feedback("x", {"planId": "x", "verdict": "hold"})[0], True)
            for p in (path, review):
                with self.subTest(mode=oct(mode), path=p):
                    self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), mode)
            made = [c[0] for c in made.call_args_list if c[0][1] & os.O_CREAT]  # not read_text's reads
            self.assertEqual([c[2] if len(c) > 2 else None for c in made], [mode, mode])

    def test_on_windows_a_rewrite_leaves_the_read_only_flag_behind(self):
        # Windows has no mode but a read-only flag: on the temporary file it would stop
        # both the replace and the cleanup, and leave the pending write on disk
        state = sys.modules["prh.state"]
        path = write(self.root, "state.jsonl", "old\n")
        os.chmod(path, 0o444)
        with mock.patch.object(state.os, "name", "nt"), mock.patch("os.open", wraps=os.open) as made, \
                mock.patch("os.chmod") as chmod:
            state._replace_file(path, "new\n")
        self.assertEqual(made.call_args[0][2], 0o666)
        chmod.assert_not_called()

    def test_a_rewrite_never_removes_a_temporary_file_it_did_not_make(self):
        # another writer's file at the same temporary name: the exclusive create
        # fails, and both that file and the destination stay as they were
        state = sys.modules["prh.state"]
        fixed = state.uuid.UUID(int=int("2" * 32, 16))
        path = write(self.root, "state.jsonl", "old\n")
        other = write(self.root, f".{fixed.hex}.tmp", "other write")
        with mock.patch.object(state.uuid, "uuid4", return_value=fixed), self.assertRaises(FileExistsError):
            state._replace_file(path, "new\n")
        self.assertEqual((read(path), read(other)), ("old\n", "other write"))

    def test_a_line_nested_too_deep_is_skipped(self):
        # Python 3.9 parses neither line; 3.15 parses the second but cannot write it out again.
        # A record with brackets in its text is not deep.
        state = sys.modules["prh.state"]
        note = lambda i: json.dumps({"id": i, "op": "add", "srckey": "x", "text": "[{" * 100})
        for path in (serve.annotation_path("x"), serve.removed_path("x")):
            self.write_lines(path, note("a"), *DEEP_LINES, note("b"))
        self.assertEqual([n["id"] for n in serve.load_annotations("x")], ["a", "b"])
        self.assertEqual([c["id"] for c in serve.load_removed("x")], ["a", "b"])
        self.assertEqual(serve.edit_annotation("x", "a", "changed"), 1)
        self.assertEqual(serve.remove_annotation("x", "b"), 1)
        state.append_annotation("x", {"id": "c", "srckey": "x", "text": "c"}, "c" * 24)
        serve._append_removed_event("x", {"op": "remove", "id": "a", "cid": "u"})
        self.assertEqual([n["text"] for n in serve.load_annotations("x")], ["changed", "c"])
        self.assertEqual([c["id"] for c in serve.load_removed("x")], ["b"])
        for path in (serve.annotation_path("x"), serve.removed_path("x")):
            self.assertIn("\n".join(DEEP_LINES), read(path))

    def test_every_reader_of_a_log_agrees_on_which_lines_are_records(self):
        # A padded or non-finite line is a record to every reader, the duplicate
        # checks of a retried add included; an undecodable, deep or non-object line is
        # a record to none, so a retry naming its client id is saved as a new one.
        state = sys.modules["prh.state"]

        def rec(i, srckey="x"):
            return {"op": "add", "id": i, "srckey": srckey, "text": i, "cid": "k_" + i, "cids": ["k_" + i]}

        def lines(srckey="x"):
            pad = "\xa0" + json.dumps(rec("pad", srckey)) + " "
            inf = json.dumps(rec("inf", srckey)).replace('"text"', '"gstart": 1e400, "gend": NaN, "text"')
            bad = BAD_LINE.replace(b'"text"', b'"cid": "k_bad", "cids": ["k_bad"], "text"')
            deep = DEEP_LINES[1].replace('"text"', '"cid": "k_deep", "cids": ["k_deep"], "text"')
            return pad, inf, bad, DEEP_LINES[0], deep, '[{"cid": "k_list"}]', "null"

        for key in ("x", "a/leaf"):
            with self.subTest(key=key):
                shutil.rmtree(self.state, True)
                name = "x" if key == "x" else "a_leaf"  # a nested key reads the legacy flattened log
                logs = [self.write_lines(os.path.join(self.state, folder, name + ".jsonl"), *lines(key))
                        for folder in ("annotations-removed", "annotations")]
                self.assertEqual([c["id"] for c in serve.load_removed(key)], ["pad", "inf"])
                self.assertEqual([n["id"] for n in serve.load_annotations(key)], ["pad", "inf"])
                for i in ("pad", "inf"):  # a retry finds the record it made
                    self.assertEqual(serve._append_removed_event(key, rec(i, key))["id"], i)
                    self.assertEqual(state.append_annotation(key, dict(rec(i, key), id="new"), "k_" + i)["id"], i)
                for i in ("bad", "deep", "list"):  # these lines hold no record, so the add is new
                    self.assertEqual(serve._append_removed_event(key, rec(i, key))["id"], i)
                    self.assertEqual(state.append_annotation(key, rec(i, key), "k_" + i)["id"], i)
                self.assertEqual([c["id"] for c in serve.load_removed(key)], ["pad", "inf", "bad", "deep", "list"])
                self.assertEqual([n["id"] for n in serve.load_annotations(key)], ["pad", "inf", "bad", "deep", "list"])
                self.assertEqual(serve.edit_annotation(key, "pad", "edited"), 1)
                self.assertEqual(serve.remove_annotation(key, "inf"), 1)
                self.assertEqual([n["text"] for n in serve.load_annotations(key)], ["edited", "bad", "deep", "list"])
                for path in logs:  # a bare key's rewrite keeps the lines it cannot read, byte for byte
                    for line in lines(key)[2:]:
                        self.assertIn(line if isinstance(line, bytes) else line.encode("utf-8"), self.raw(path))


# Run under a non-UTF-8 locale: loads a project's non-ASCII files and saves a review.
LOCALE_CHILD = r"""
import importlib.util, json, locale, sys
spec = importlib.util.spec_from_file_location("serve_child", sys.argv[1])
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)
root = sys.argv[2]
serve.CFG.update(plansDir=root + "/plans", stateDir=root + "/state", source="generic",
                 auditsDir=None, token=None)
state = sys.modules["prh.state"]
plans = serve.load_plans()
progress = serve.get_progress()["cafe"]["label"]  # before the save mirrors its verdict
# escapes, not literals: argv must decode in any locale, even one this machine lacks
state.save_feedback("cafe", {"planId": "cafe", "verdict": "hold", "notes": "na\u00efve \u6771\u4eac"})
state.append_annotation("cafe", {"id": "fb_1", "srckey": "cafe", "text": "na\u00efve \u6771\u4eac"})
print(json.dumps({
    "encoding": locale.getpreferredencoding(False),
    "titles": [p["title"] for p in plans],
    "doc": sys.modules["prh.loader"].plan_doc_html(plans[0], "proposal.md"),
    "audits": [a["title"] for a in serve.load_audits()],
    "progress": progress,
    "review": serve.get_feedback("cafe")["notes"],
    "note": serve.load_annotations("cafe")[0]["text"],
}))
"""


# Run under a non-UTF-8 locale: loads the theme.
THEME_CHILD = r"""
import importlib.util, json, locale, sys
spec = importlib.util.spec_from_file_location("serve_child", sys.argv[1])
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)
serve.CFG["themePath"] = sys.argv[2]
print(json.dumps([locale.getpreferredencoding(False), sys.modules["prh.shell"].load_theme_css()]))
"""


class Encoding(ProjectCase):
    """Every text file is UTF-8 whatever the locale. Windows' cp1252 read café as cafÃ©
    and dropped a plan titled 東京 (its UTF-8 holds a byte cp1252 leaves undefined)."""

    def test_utf8_files_under_a_non_utf8_locale(self):
        write(self.plans, "cafe/plan.json", json.dumps({"title": "café"}, ensure_ascii=False))
        write(self.plans, "cafe/proposal.md", "# Café\n\nnaïve — 東京\n")
        write(self.plans, "tokyo/plan.json", json.dumps({"title": "東京"}, ensure_ascii=False))
        self.state_file("audits/a.json", json.dumps({"title": "Ünïcode"}, ensure_ascii=False))
        self.state_file("progress.json", json.dumps({"cafe": {"label": "Prêt"}}, ensure_ascii=False))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PLAN_HUB_", "PYTHONUTF8", "PYTHONIOENCODING", "LC_"))}
        env.update(LC_ALL="en_US.ISO8859-1", LANG="en_US.ISO8859-1")
        done = subprocess.run([sys.executable, "-X", "utf8=0", "-c", LOCALE_CHILD, SERVE, self.root],
                              env=env, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        seen = json.loads(done.stdout.decode("ascii").splitlines()[-1])
        if "utf" in seen["encoding"].lower().replace("-", ""):
            self.skipTest("no non-UTF-8 locale on this machine")
        self.assertEqual(seen["titles"], ["café", "東京"])
        self.assertIn("<p>naïve — 東京</p>", seen["doc"])
        self.assertEqual((seen["audits"], seen["progress"], seen["review"], seen["note"]),
                         (["Ünïcode"], "Prêt", "naïve 東京", "naïve 東京"))

    def test_a_file_in_the_locale_encoding_still_loads(self):
        # older builds read plans, documents, audits and progress in the locale's
        # encoding, so a cp1252 file that loaded on Windows still does: strictly
        def cp1252(rel, text):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(text.encode("cp1252"))

        cp1252("plans/old/plan.json", '{"title": "café “quoted”", "docs": ["proposal.md"]}')
        cp1252("plans/old/proposal.md", "# Café\n\nnaïve “quoted”\n")
        cp1252("state/audits/a.json", '{"title": "Ünïcode"}')
        cp1252("state/progress.json", '{"old": {"label": "Prêt"}}')
        with open(os.path.join(self.root, "plans/old/neither.md"), "wb") as fh:
            fh.write(b"caf\xc3 \x81")  # invalid UTF-8, and 0x81 is undefined in cp1252
        with mock.patch("locale.getpreferredencoding", return_value="cp1252"):
            plan, = serve.load_plans()
            self.assertEqual(plan["title"], "café “quoted”")
            self.assertIn("<p>naïve “quoted”</p>", sys.modules["prh.loader"].plan_doc_html(plan, "proposal.md"))
            self.assertEqual([a["title"] for a in serve.load_audits()], ["Ünïcode"])
            self.assertEqual(serve.get_progress()["old"]["label"], "Prêt")
            with self.assertRaises(UnicodeDecodeError):  # never decoded lossily
                sys.modules["prh.config"].read_text(os.path.join(plan["_dir"], "neither.md"))
            self.assertIsNone(sys.modules["prh.loader"].plan_doc_html(plan, "neither.md"))  # so left out

    def test_a_theme_is_read_in_the_locale_s_encoding_as_before(self):
        # not UTF-8 first, as read_text does by default: that would change what loads
        theme, raw = os.path.join(self.root, "theme.css"), "/* caf\u00e9 */".encode("utf-8")
        with open(theme, "wb") as fh:
            fh.write(raw)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PLAN_HUB_", "PYTHONUTF8", "PYTHONIOENCODING", "LC_"))}
        env.update(LC_ALL="en_US.ISO8859-1", LANG="en_US.ISO8859-1")
        done = subprocess.run([sys.executable, "-X", "utf8=0", "-c", THEME_CHILD, SERVE, theme],
                              env=env, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        encoding, css = json.loads(done.stdout.decode("ascii").splitlines()[-1])
        if "utf" in encoding.lower().replace("-", ""):
            self.skipTest("no non-UTF-8 locale on this machine")
        try:
            expected = raw.decode(encoding)  # ISO 8859-1 where the machine has it
        except UnicodeDecodeError:  # ASCII where it does not: unreadable before, missing now
            expected = ""
        self.assertEqual(css, expected)


class Receipts(ProjectCase):
    """What a copied hub or a retried save finds in the state directory."""

    def test_a_copied_state_dir_gets_its_own_hub_id(self):
        state = sys.modules["prh.state"]
        first = state.hub_id()
        self.assertEqual(state.hub_id(), first)
        link = os.path.join(self.root, "link")  # the same directory by another path
        os.symlink(self.state, link)
        serve.CFG["stateDir"] = link
        self.assertEqual(state.hub_id(), first)
        copy = os.path.join(self.root, "copy")
        shutil.copytree(self.state, copy)
        serve.CFG["stateDir"] = copy
        second = state.hub_id()
        self.assertNotEqual(second, first)
        self.assertEqual(state.hub_id(), second)
        serve.CFG["stateDir"] = self.state
        self.assertEqual(state.hub_id(), first)
        # an id with no record of its directory may be a copy too: replaced
        os.remove(os.path.join(self.state, "hub-id.for"))
        self.assertNotIn(state.hub_id(), (first, second))

    def test_a_state_dir_ending_in_a_space_keeps_its_hub_id(self):
        state = sys.modules["prh.state"]
        serve.CFG["stateDir"] = self.state + " "
        first = state.hub_id()
        self.assertEqual(state.hub_id(), first)

    def test_hub_id_gives_the_id_on_disk_when_another_hub_writes_over_its_own(self):
        # two hubs on one state folder: a page must carry the id its save is checked against
        state = sys.modules["prh.state"]
        mark = state.tokens.mark_made_for

        def mark_then_lose(sd, name):
            mark(sd, name)
            write(sd, "hub-id", "0123456789abcdef")  # the other hub's, written meanwhile

        with mock.patch.object(state.tokens, "mark_made_for", mark_then_lose):
            self.assertEqual(state.hub_id(), "0123456789abcdef")
        self.assertEqual(state.hub_id(), "0123456789abcdef")

    def test_a_new_hub_id_that_will_not_decode_is_made_once_more_and_no_further(self):
        state = sys.modules["prh.state"]
        mark, made = state.tokens.mark_made_for, []

        def mark_then_garble(sd, name):
            mark(sd, name)
            made.append(name)
            if len(made) <= garbled:
                with open(os.path.join(sd, "hub-id"), "wb") as fh:
                    fh.write(b"\x81")

        with mock.patch.object(state.tokens, "mark_made_for", mark_then_garble):
            garbled = 1
            new = state.hub_id()
            self.assertEqual((new, len(made)), (read(os.path.join(self.state, "hub-id")), 2))
            shutil.rmtree(self.state)
            made.clear()
            garbled = 5  # more than it may try
            with self.assertRaises(UnicodeDecodeError):
                state.hub_id()
            self.assertEqual(len(made), 2)

    def test_a_stored_hub_id_that_is_empty_or_not_an_id_is_replaced(self):
        # a page with no id sends an empty one, which no hub could tell from "no hub named"
        state = sys.modules["prh.state"]
        first = state.hub_id()
        for stored in ("", "\n", " ", "not-an-id", "0123456789ABCDEF", "0123456789abcde", "0123456789abcdef0"):
            with self.subTest(stored=stored):
                write(self.state, "hub-id", stored)  # its record, hub-id.for, is as it was
                new = state.hub_id()
                self.assertRegex(new, r"\A[0-9a-f]{16}\Z")
                self.assertNotEqual(new, first)
                self.assertEqual((read(os.path.join(self.state, "hub-id")), state.hub_id()), (new, new))

    def test_a_new_hub_id_that_is_emptied_is_made_once_more_and_no_further(self):
        state = sys.modules["prh.state"]
        mark, made = state.tokens.mark_made_for, []

        def mark_then_empty(sd, name):
            mark(sd, name)
            made.append(name)
            if len(made) <= emptied:
                write(sd, "hub-id", "")

        with mock.patch.object(state.tokens, "mark_made_for", mark_then_empty):
            emptied = 1
            new = state.hub_id()
            self.assertEqual((new, len(made)), (read(os.path.join(self.state, "hub-id")), 2))
            self.assertRegex(new, r"\A[0-9a-f]{16}\Z")
            shutil.rmtree(self.state)
            made.clear()
            emptied = 5  # more than it may try: no empty id is handed out
            with self.assertRaises(ValueError):
                state.hub_id()
            self.assertEqual(len(made), 2)

    def test_a_hub_id_that_cannot_be_read_back_raises_as_before(self):
        # the replacement keeps the file's mode, so with no record the new id is unreadable too
        path = self.state_file("hub-id", "0123456789abcdef")
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o600)
        if os.access(path, os.R_OK):  # root, or a filesystem without such a mode
            self.skipTest("cannot make a file unreadable here")
        with self.assertRaises(PermissionError):
            sys.modules["prh.state"].hub_id()

    def test_a_token_record_that_will_not_decode_still_raises(self):
        # hub_id replaces its own garbled files; the token, the owner's way in, is
        # neither adopted nor replaced behind their back
        token = self.state_file("token", "kept-token\n")
        record = os.path.join(self.state, "token.for")
        with open(record, "wb") as fh:
            fh.write(b"\x81\n")
        for call in (lambda: tokens.made_for(self.state, "token"), lambda: tokens.ensure_token(self.state)):
            with self.assertRaises(UnicodeDecodeError):
                call()
        with open(record, "rb") as fh:
            self.assertEqual((read(token), fh.read()), ("kept-token\n", b"\x81\n"))


# ─── HTTP ────────────────────────────────────────────────────────────────────

class InProcess(ProjectCase):
    """What needs a server or a writer paused in a set place."""

    def setUp(self):
        super().setUp()
        # the threads that never read a test's FIFO: those from before it, and its servers' loops
        self.not_readers = set(threading.enumerate())

    def test_a_stalled_body_gets_408(self):
        address = self.serve_in_process(type("Quick", (serve.HubHandler,), {
            "timeout": 0.3, "log_message": lambda *args: None}))
        sock = socket.create_connection(address, timeout=3)
        self.addCleanup(sock.close)
        sock.sendall(b"POST /anno-feedback-add HTTP/1.1\r\nHost: x\r\nContent-Length: 90\r\n\r\npage=alpha")
        reply = sock.makefile("rb").read()  # ends because the server closes
        self.assertRegex(reply, rb"^HTTP/1\.1 408 ")
        self.assertIn(b"Connection: close", reply)
        self.assertEqual(serve.load_annotations("alpha"), [])

    def test_a_plan_json_that_is_a_list_drops_no_request(self):
        write(self.plans, "good/plan.json", {})
        write(self.plans, "bad/plan.json", "[]")
        _, port = self.serve_in_process(type("Quiet", (serve.HubHandler,), {"log_message": lambda *args: None}))
        for path, expected in (("/version?plan=good", 200), ("/version?plan=bad", 404),
                               ("/", 200), ("/plan/good", 200)):
            with self.subTest(path=path):
                self.assertEqual(fetch(port, path)[0], expected)

    def test_a_text_field_that_is_no_string_makes_plan_json_invalid(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "good/plan.json", {})
        write(self.plans, "hub/plans/leaf/plan.json", {})
        write(self.root, "openspec/changes/demo/proposal.md", "# Demo")
        address = self.quiet_server()
        fields = ("id", "num", "title", "tagline", "branch", "effort", "risk", "headline")
        for field in fields:
            for value in ([], {}, 5):
                with self.subTest(field=field, value=value):
                    # a leaf is skipped; a sub-hub and an OpenSpec change take defaults
                    meta = {"title": "Odd one", field: value}
                    for rel in ("plans/bad/plan.json", "plans/hub/plans/odd/plan.json",
                                "plans/hub/plan.json", "openspec/changes/demo/plan.json"):
                        write(self.root, rel, meta)
                    for path, expected in (("/version?plan=bad", 404), ("/plan/bad", 404), ("/", 200),
                                           ("/version?plan=good", 200), ("/plan/good", 200),
                                           ("/version?plan=hub/odd", 404), ("/hub/hub", 200),
                                           ("/hub/hub/plan/odd", 404), ("/hub/hub/plan/leaf", 200)):
                        self.assertEqual(self.get_status(address, path), expected, path)
                    self.assertEqual([p["id"] for p in serve.load_plans()], ["good", "hub"])
                    # the sub-hub's id is ignored, so it alone does not spoil the title
                    self.assertEqual(loader.hub_title(("hub",)), "Odd one" if field == "id" else "Hub")
                    with mock.patch.dict(serve.CFG, source="openspec"), mock.patch.object(loader, "REPO", self.root):
                        self.assertEqual([(p["id"], p["title"]) for p in serve.load_plans()], [("demo", "Demo")])
                        for path in ("/", "/plan/demo", "/version?plan=demo"):
                            self.assertEqual(self.get_status(address, path), 200, path)

    def test_a_null_text_field_counts_as_left_out(self):
        write(self.plans, "hub/plans/leaf/plan.json", {})
        address = self.quiet_server()
        for field in ("id", "num", "title", "tagline", "branch", "effort", "risk", "headline"):
            with self.subTest(field=field):
                write(self.plans, "nil/plan.json", {field: None})
                write(self.plans, "hub/plans/nil/plan.json", {field: None})
                write(self.plans, "hub/plan.json", {field: None})
                for path in ("/", "/version?plan=nil", "/plan/nil", "/hub/hub",
                             "/version?plan=hub/nil", "/hub/hub/plan/nil"):
                    self.assertEqual(self.get_status(address, path), 200, path)

    def get_page(self, address, path):
        conn = http.client.HTTPConnection(*address, timeout=2)
        with contextlib.closing(conn):
            conn.request("GET", path)
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8")

    # what each container field of SHAPED shows on the plan page
    SHAPED = {"title": "Shaped plan", "docs": ["doc.md"], "mockups": ["a.html"],
              "decisions": [{"id": "d1", "q": "Pick a layout", "options": [{"v": "x", "label": "Layout X"}]}]}
    SHOWN = {"docs": "Doc words.", "mockups": "Proposed UI", "decisions": "name='dec__d1'"}
    # a number, a string, an object, null and a list of nothing but wrong items
    WRONG = (5, "a.html", {"doc.md": 1, "a.html": 1, "id": "d1"}, None, [5, None, [], 2.5, True])

    def shaped_plan(self):
        write(self.plans, "a/doc.md", "# Doc\n\nDoc words.\n")
        write(self.plans, "a/a.html", "<p>A</p>")
        write(self.plans, "a/b.html", "<p>B</p>")
        return self.quiet_server()

    def test_a_container_field_of_the_wrong_type_counts_as_left_out(self):
        address = self.shaped_plan()
        for field in self.SHOWN:
            for value in self.WRONG:
                with self.subTest(field=field, value=value):
                    write(self.plans, "a/plan.json", dict(self.SHAPED, **{field: value}))
                    status, page = self.get_page(address, "/plan/a")
                    self.assertEqual(status, 200)
                    for other, marker in self.SHOWN.items():  # the rest of the plan still shows
                        (self.assertNotIn if other == field else self.assertIn)(marker, page)
                    self.assertEqual(self.get_status(address, "/version?plan=a"), 200)
                    status, index = self.get_page(address, "/")
                    self.assertEqual(status, 200)
                    self.assertIn("Shaped plan", index)

    def test_an_item_of_the_wrong_type_is_skipped_on_its_own(self):
        address = self.shaped_plan()
        write(self.plans, "a/plan.json", {
            "docs": [5, None, ["doc.md"], {"doc.md": 1}, "doc.md", True],
            "mockups": [5, None, ["b.html"], {"file": "b.html", "title": 5}, {"file": 5}, "a.html",
                        {"file": "b.html", "title": None, "caption": "Caption B"}],
            "decisions": [5, "d0", None, ["d0"], {"q": "No id"}, {"id": 5, "q": "Number id"},
                          {"id": "d0", "q": 7}, {"id": "d0", "q": "Help list", "help": []},
                          {"id": "d1", "q": "Pick a layout", "help": None, "options": [
                              5, "x", None, {"v": "y"}, {"v": 1, "label": "Number v"},
                              {"v": "z", "label": "Layout Z", "preview": 5},
                              {"v": "x", "label": "Layout X", "preview": None}]},
                          {"id": "d2", "q": "Options a number", "options": 5}]})
        status, page = self.get_page(address, "/plan/a")
        self.assertEqual(status, 200)
        self.assertEqual(page.count("Doc words."), 1)
        # each frame names its file twice: in the iframe and in its "Open full" link
        self.assertEqual((page.count("<iframe"), page.count("/-/a.html'"), page.count("/-/b.html'")), (2, 2, 2))
        self.assertIn("Caption B", page)
        self.assertEqual(re.findall(r"name='dec__(\w+)'", page), ["d1"])  # its one good option
        self.assertEqual(re.findall(r"<legend class='q'>([^<]*)</legend>", page)[1:],
                         ["Pick a layout", "Options a number"])
        self.assertIn("Layout X", page)
        for gone in ("No id", "Number id", "Help list", "Number v", "Layout Z"):
            self.assertNotIn(gone, page)
        self.assertIn("0 of 2 decisions answered", page)
        self.assertEqual(self.get_status(address, "/version?plan=a"), 200)
        self.assertEqual(self.get_status(address, "/"), 200)

    def test_a_decision_options_field_of_the_wrong_type_counts_as_left_out(self):
        address = self.shaped_plan()
        for value in self.WRONG:
            with self.subTest(value=value):
                write(self.plans, "a/plan.json", {"decisions": [
                    {"id": "d1", "q": "Pick a layout", "options": value},
                    {"id": "d2", "q": "Another", "options": [{"v": "x", "label": "Layout X"}]}]})
                status, page = self.get_page(address, "/plan/a")
                self.assertEqual(status, 200)
                self.assertEqual(re.findall(r"<input type='radio' name='dec__(\w+)'", page), ["d2"])
                self.assertIn("Pick a layout", page)

    def test_openspec_docs_of_the_wrong_type_are_found_as_when_left_out(self):
        loader = sys.modules["prh.loader"]
        # the first paragraph is the inferred tagline; only the document shows the second
        write(self.root, "openspec/changes/demo/proposal.md", "# Demo\n\nTagline words.\n\nBody-only words.\n")
        serve.CFG["source"] = "openspec"
        address = self.quiet_server()
        with mock.patch.object(loader, "REPO", self.root):
            for value in self.WRONG:
                with self.subTest(value=value):
                    write(self.root, "openspec/changes/demo/plan.json", {"docs": value, "decisions": value})
                    status, page = self.get_page(address, "/plan/demo")
                    self.assertEqual(status, 200)
                    # a list of nothing but wrong items is still a list: an empty one, as written
                    (self.assertNotIn if isinstance(value, list) else self.assertIn)("Body-only words.", page)
                    for path in ("/", "/version?plan=demo"):
                        self.assertEqual(self.get_status(address, path), 200, path)

    def test_an_audit_shaped_wrong_lists_the_rest(self):
        address = self.quiet_server()
        write(self.plans, "a/plan.json", {})
        good = {"title": "Good audit", "planId": "a", "pattern": {"buggy": "x", "correct": "y"}, "findings": [
            {"file": "kept.py", "before": ["old line"], "after": ["new line"]}]}
        self.state_file("audits/good.json", good)
        mixed = {"findings": [5, None, "x", {"file": 5}, {"file": "f.py", "status": ["fixed"]},
                              {"file": "kept.py", "status": "fixed", "after": "new line",
                               "before": [5, {"text": 5}, "old line", {"text": "stale words", "kind": []}]}]}
        cases = [{field: value} for field in ("findings", "pattern") for value in self.WRONG]
        cases += [mixed, {"pattern": {"buggy": 5, "correct": "y"}}, {"findings": [{"file": "kept.py", "before": 5}]}]
        for case in cases:
            with self.subTest(case=case):
                self.state_file("audits/odd.json", dict(good, title="Odd audit", **case))
                status, page = self.get_page(address, "/audit/odd")
                self.assertEqual(status, 200)
                for path in ("/", "/plan/a"):
                    status, listed = self.get_page(address, path)
                    self.assertEqual(status, 200, path)
                    self.assertIn("Odd audit", listed, path)
                if case is mixed:  # one finding kept, with only its good lines; an After that is a string has none
                    self.assertEqual((page.count("kept.py"), page.count("f.py")), (1, 0))
                    self.assertIn("old line", page)
                    self.assertNotIn("stale words", page)
                    self.assertNotIn("new line", page)
        for field in ("id", "title", "planId", "why", "summary"):
            for value in ([], {}, 5):
                with self.subTest(field=field, value=value):
                    self.state_file("audits/odd.json", dict(good, **{field: value}))
                    self.assertEqual([a["id"] for a in serve.load_audits()], ["good"])
                    self.assertEqual(self.get_status(address, "/"), 200)
                    self.assertEqual(self.get_status(address, "/audit/odd"), 404)

    def fifo(self, path):
        """A FIFO made at path. Should a read wait on it, which get_page's two-second
        limit turns into a failure, the cleanup releases the reader and removes the
        FIFO, so the reader cannot go on to wait on it, or on another test FIFO, again.
        Make it after the server, so that runs before the server stops."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.mkfifo(path)
        self.addCleanup(self.release_fifo, path)
        return path

    def release_fifo(self, path):
        """Lets every thread of this test that waits on the FIFO at path go on, then
        removes it, so no later read can wait on it. Anything else at path is left alone.

        Opened to read and write, the FIFO never makes this wait, and it is the writer
        a reader's open waits for; closing it ends a reader's read. A reader woken
        only after the close may wait in its read for the next writer (as macOS does),
        so this opens and closes it again until those threads have finished, for two
        seconds at most."""
        deadline = time.monotonic() + 2
        while True:
            try:
                if not stat.S_ISFIFO(os.lstat(path).st_mode):
                    return
                os.close(os.open(path, os.O_RDWR | os.O_NONBLOCK))
            except FileNotFoundError:
                return
            waiting = [t for t in threading.enumerate() if t not in self.not_readers and t.is_alive()]
            if not waiting or time.monotonic() > deadline:
                break
            waiting[0].join(0.05)
        os.unlink(path)

    SWAPS = ("a directory", "a FIFO", "a link to the null device")

    @contextlib.contextmanager
    def swapped_after_check(self, module, name, path, kind):
        """module.name patched so that, as it is first called for path, the regular
        file there becomes kind: what the hub checked is not what it then reads.
        The file is put back afterwards."""
        real, text = getattr(module, name), read(path)

        def swap_then_call(p, *args):
            if p == path and stat.S_ISREG(os.lstat(path).st_mode):
                os.unlink(path)
                if kind == "a directory":
                    os.mkdir(path)
                elif kind == "a FIFO":
                    self.fifo(path)
                else:
                    os.symlink(os.devnull, path)
            return real(p, *args)

        try:
            with mock.patch.object(module, name, swap_then_call):
                yield
        finally:
            self.release_fifo(path)
            if os.path.isdir(path) and not os.path.islink(path):
                os.rmdir(path)
            elif os.path.lexists(path):
                os.unlink(path)
            write(os.path.dirname(path), os.path.basename(path), text)

    def swaps(self):
        if not os.path.isdir("/dev/fd") or not hasattr(os, "mkfifo"):
            self.skipTest("needs /dev/fd and FIFOs")
        return self.SWAPS

    def test_a_plan_document_swapped_after_its_check_is_left_out(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "a/plan.json", {"title": "Steady plan", "docs": ["doc.md", "other.md"]})
        doc = write(self.plans, "a/doc.md", "# Doc\n\nDoc words.\n")
        write(self.plans, "a/other.md", "# Other\n\nOther words.\n")
        address = self.quiet_server()
        kinds = self.swaps()
        for kind in kinds:  # before any request, so no connection's descriptor comes or goes
            with self.subTest(kind=kind), self.swapped_after_check(loader, "md_file_to_html", doc, kind):
                before = open_fds()
                self.assertIsNone(within(2, loader.plan_doc_html, loader.find_plan("a"), "doc.md"))
                self.assertEqual(open_fds(), before)
        for kind in kinds:
            with self.subTest(kind=kind), self.swapped_after_check(loader, "md_file_to_html", doc, kind):
                status, page = self.get_page(address, "/plan/a")
                self.assertEqual(status, 200)
                self.assertIn("Other words.", page)
                self.assertNotIn("Doc words.", page)

    def test_a_research_document_swapped_after_it_is_listed_is_not_found(self):
        pages = sys.modules["prh.pages"]
        doc = write(self.root, "research/real.md", "# Real notes\n\nWords.\n")
        address = self.quiet_server()
        kinds = self.swaps()
        for kind in kinds:
            with self.subTest(kind=kind), self.swapped_after_check(pages, "md_file_to_html", doc, kind):
                listed = sys.modules["prh.loader"].load_research_docs()[0]
                before = open_fds()
                with self.assertRaises(OSError):
                    within(2, pages.render_doc, listed, "")
                self.assertEqual(open_fds(), before)
        for kind in kinds:
            with self.subTest(kind=kind), self.swapped_after_check(pages, "md_file_to_html", doc, kind):
                self.assertEqual(self.get_status(address, "/docs/real"), 404)
        self.assertEqual(self.get_status(address, "/docs/real"), 200)

    def test_an_openspec_proposal_swapped_after_its_check_takes_the_defaults(self):
        loader = sys.modules["prh.loader"]
        proposal = write(self.root, "openspec/changes/demo/proposal.md", "# Demo title\n\nDemo tagline.\n")
        serve.CFG["source"] = "openspec"
        address = self.quiet_server()
        kinds = self.swaps()
        with mock.patch.object(loader, "REPO", self.root):
            for kind in kinds:
                with self.subTest(kind=kind), self.swapped_after_check(loader, "read_text", proposal, kind):
                    before = open_fds()
                    plans = within(2, serve.load_plans)
                    self.assertEqual(open_fds(), before)
                    self.assertEqual([(p["id"], p["title"], p["tagline"]) for p in plans],
                                     [("demo", "Untitled plan", "")])
            for kind in kinds:
                with self.subTest(kind=kind), self.swapped_after_check(loader, "read_text", proposal, kind):
                    status, index = self.get_page(address, "/")
                    self.assertEqual(status, 200)
                    self.assertIn("Untitled plan", index)
            self.assertIn("Demo title", self.get_page(address, "/")[1])

    # 0x81 is no UTF-8, and cp1252, the usual fallback on Windows, leaves it undefined
    UNDECODABLE = b"# Doc\n\nDoc words. \x81\n"
    FALLBACKS = ("utf-8", "cp1252")

    def garble(self, path):
        with open(path, "wb") as fh:
            fh.write(self.UNDECODABLE)

    def falling_back_to(self, encoding):
        """read_text with encoding as the locale's."""
        return mock.patch.object(sys.modules["prh.config"].locale, "getpreferredencoding", lambda *args: encoding)

    def test_a_plan_document_removed_before_its_size_is_read_is_left_out(self):
        write(self.plans, "a/plan.json", {"docs": ["doc.md", "other.md"]})
        doc = write(self.plans, "a/doc.md", "# Doc\n\nDoc words.\n")
        write(self.plans, "a/other.md", "# Other\n\nOther words.\n")
        address = self.quiet_server()
        real_stat, removed = os.stat, []

        def remove_then_stat(path, *args, **kwargs):
            if path == doc and not removed:
                os.unlink(path)
                removed.append(path)
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(os, "stat", remove_then_stat):
            status, page = self.get_page(address, "/plan/a")
        self.assertEqual((status, removed), (200, [doc]))
        self.assertIn("Other words.", page)
        self.assertNotIn("Doc words.", page)

    def test_an_undecodable_plan_document_is_left_out(self):
        write(self.plans, "a/plan.json", {"docs": ["doc.md", "other.md"]})
        self.garble(write(self.plans, "a/doc.md", ""))
        write(self.plans, "a/other.md", "# Other\n\nOther words.\n")
        address = self.quiet_server()
        for fallback in self.FALLBACKS:
            with self.subTest(fallback=fallback), self.falling_back_to(fallback):
                status, page = self.get_page(address, "/plan/a")
                self.assertEqual(status, 200)
                self.assertIn("Other words.", page)
                self.assertNotIn("Doc words.", page)

    def test_a_research_document_renders_and_a_missing_one_is_not_found(self):
        write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
        address = self.quiet_server()
        status, page = self.get_page(address, "/docs/real")
        self.assertEqual(status, 200)
        self.assertIn("Doc words.", page)
        status, page = self.get_page(address, "/docs/missing")
        self.assertEqual(status, 404)
        self.assertIn("Unknown research doc", page)

    def test_a_research_document_garbled_after_it_is_listed_is_not_found(self):
        pages = sys.modules["prh.pages"]
        write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
        address = self.quiet_server()
        render = pages.md_file_to_html

        def garble_then_render(path, *args):
            self.garble(path)
            return render(path, *args)

        with mock.patch.object(pages, "md_file_to_html", garble_then_render):
            status, page = self.get_page(address, "/docs/real")
        self.assertEqual(status, 404)
        self.assertIn("Unknown research doc", page)
        self.assertEqual(self.get_status(address, "/docs/real"), 404)  # still garbled, so not listed

    @contextlib.contextmanager
    def stylesheet_failing_once(self, error):
        """A research document on a server that logs as a real one does, whose next read
        of hub.css raises error. Yields the server's address and its log."""
        shell = sys.modules["prh.shell"]
        write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
        css, failures, log = os.path.join(shell.REPO, "assets", "hub.css"), [error], io.StringIO()

        def fail_once(path, *args, **kwargs):
            if path == css and failures:
                raise failures.pop()
            return open(path, *args, **kwargs)

        address = self.serve_in_process(serve.HubHandler, quiet_errors=False)
        with mock.patch.object(shell, "open", fail_once, create=True), \
                contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            yield address, log
        self.assertEqual(failures, [])

    def test_an_error_after_a_research_document_is_read_is_a_500_that_logs_no_path(self):
        shell = sys.modules["prh.shell"]
        css = os.path.join(shell.REPO, "assets", "hub.css")
        with self.stylesheet_failing_once(OSError(errno.EIO, "I/O error", css)) as (address, log):
            conn = http.client.HTTPConnection(*address, timeout=2)
            with contextlib.closing(conn):
                conn.request("GET", "/docs/real")
                resp = conn.getresponse()
                body, sock = resp.read(), conn.sock
                self.assertEqual((resp.status, resp.getheader("Content-Length"), body),
                                 (500, str(len(body)), b"500 Internal Server Error"))
                conn.request("GET", "/docs/real")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertIn(b"Doc words.", resp.read())
                self.assertIs(conn.sock, sock)  # kept open, as after a failed save
        self.assertIn("  [docs] could not render\n", log.getvalue())
        self.assertNotIn(shell.REPO, log.getvalue())
        self.assertNotIn("Traceback", log.getvalue())

    def test_another_error_after_a_research_document_is_read_is_the_servers_to_log(self):
        error = UnicodeDecodeError("utf-8", b"\x81", 0, 1, "bad")
        with self.stylesheet_failing_once(error) as (address, log):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.get_status(address, "/docs/real")
            self.assertIn("UnicodeDecodeError", log.getvalue())  # logged before the close
            self.assertEqual(self.get_status(address, "/docs/real"), 200)

    def failing_reply_once(self):
        """The next reply's write fails once its headers are out."""
        end_headers, failures = serve.HubHandler.end_headers, [OSError(errno.EIO, "reply write failed")]

        def write_then_fail(handler):
            end_headers(handler)
            if failures:
                raise failures.pop()

        return mock.patch.object(serve.HubHandler, "end_headers", write_then_fail)

    def cut_off_status(self, address, path, method="GET", body=None):
        """The status of a reply whose body never comes."""
        conn = http.client.HTTPConnection(*address, timeout=2)
        with contextlib.closing(conn):
            conn.request(method, path, body)
            resp = conn.getresponse()
            with self.assertRaises(http.client.IncompleteRead):
                resp.read()
            return resp.status

    def assert_only_the_write_is_logged(self, log, path):
        self.assertEqual((log.count("Traceback"), log.count("reply write failed")), (1, 1), log)
        self.assertNotIn("During handling of the above exception", log)
        self.assertNotIn(path, log)

    def test_a_500_that_cannot_be_written_logs_no_render_error(self):
        css = os.path.join(sys.modules["prh.shell"].REPO, "assets", "hub.css")
        with self.stylesheet_failing_once(OSError(errno.EIO, "I/O error", css)) as (address, log):
            with self.failing_reply_once():
                self.assertEqual(self.cut_off_status(address, "/docs/real"), 500)
            self.assert_only_the_write_is_logged(log.getvalue(), css)
            self.assertIn("  [docs] could not render\n", log.getvalue())
            self.assertEqual(self.get_status(address, "/docs/real"), 200)

    def test_a_404_that_cannot_be_written_logs_no_read_error(self):
        pages = sys.modules["prh.pages"]
        doc = write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
        address = self.serve_in_process(serve.HubHandler, quiet_errors=False)
        render, log = pages.md_file_to_html, io.StringIO()

        def garble_then_render(path, *args):
            self.garble(path)
            return render(path, *args)

        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            with mock.patch.object(pages, "md_file_to_html", garble_then_render), self.failing_reply_once():
                self.assertEqual(self.cut_off_status(address, "/docs/real"), 404)
            self.assert_only_the_write_is_logged(log.getvalue(), doc)
            write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
            self.assertEqual(self.get_status(address, "/docs/real"), 200)

    def test_an_undecodable_openspec_proposal_takes_the_defaults(self):
        loader = sys.modules["prh.loader"]
        self.garble(write(self.root, "openspec/changes/demo/proposal.md", ""))
        write(self.root, "openspec/changes/demo/design.md", "# Design\n\nDesign words.\n")
        serve.CFG["source"] = "openspec"
        address = self.quiet_server()
        with mock.patch.object(loader, "REPO", self.root):
            for fallback in self.FALLBACKS:
                with self.subTest(fallback=fallback), self.falling_back_to(fallback):
                    status, index = self.get_page(address, "/")
                    self.assertEqual(status, 200)
                    self.assertIn("Untitled plan", index)
                    status, page = self.get_page(address, "/plan/demo")
                    self.assertEqual(status, 200)
                    self.assertIn("Design words.", page)
                    self.assertNotIn("Doc words.", page)

    # a page of each kind: every one is framed with the theme and the hub's id
    FRAMED = (("/", 200), ("/_styleguide", 200), ("/docs/real", 200), ("/plan/a", 200), ("/nowhere", 404))

    def framed_pages(self):
        """A server for the FRAMED pages, with a theme file of the test's own."""
        write(self.plans, "a/plan.json", {})
        write(self.root, "research/real.md", "# Real notes\n\nDoc words.\n")
        serve.CFG["themePath"] = theme = write(self.root, "theme.css", "/* theme words */")
        address = self.quiet_server()
        self.assertIn("theme words", self.get_page(address, "/")[1])
        return address, theme

    def assert_framed_without_the_theme(self, address, path, expected):
        status, page = self.get_page(address, path)  # reads the whole body
        self.assertEqual(status, expected)
        self.assertIn("</html>", page)
        self.assertNotIn("theme words", page)

    def test_a_theme_that_will_not_decode_counts_as_missing(self):
        address, theme = self.framed_pages()
        with open(theme, "wb") as fh:
            fh.write(b"/* theme words \x81 */")
        for fallback in self.FALLBACKS:
            for path, expected in self.FRAMED:
                with self.subTest(fallback=fallback, path=path), self.falling_back_to(fallback):
                    self.assert_framed_without_the_theme(address, path, expected)

    def assert_a_theme_lost_after_its_check_counts_as_missing(self, then):
        """then(theme) runs between the check that finds the theme and its read."""
        address, theme = self.framed_pages()
        isfile, lost = os.path.isfile, []

        def check_then_lose(path):
            found = isfile(path)
            if path == theme and found:
                os.unlink(theme)
                then(theme)
                lost.append(path)
            return found

        for path, expected in self.FRAMED:
            with self.subTest(path=path):
                write(self.root, "theme.css", "/* theme words */")
                try:
                    with mock.patch.object(os.path, "isfile", check_then_lose):
                        self.assert_framed_without_the_theme(address, path, expected)
                finally:
                    self.release_fifo(theme)  # frees a server thread that waits on it
        self.assertEqual(len(lost), len(self.FRAMED))

    def test_a_theme_removed_after_its_check_counts_as_missing(self):
        self.assert_a_theme_lost_after_its_check_counts_as_missing(lambda theme: None)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_a_theme_swapped_for_a_fifo_after_its_check_counts_as_missing(self):
        self.assert_a_theme_lost_after_its_check_counts_as_missing(self.fifo)

    def assert_a_garbled_id_file_is_replaced(self, name):
        state = sys.modules["prh.state"]
        address, _ = self.framed_pages()
        for path, expected in self.FRAMED:
            with self.subTest(path=path):
                old = state.hub_id()
                self.garble(os.path.join(self.state, name))
                status, page = self.get_page(address, path)
                self.assertEqual(status, expected)
                new = re.search(r'data-hub="([0-9a-f]{16})"', page)[1]
                self.assertNotEqual(new, old)
                self.assertEqual(state.hub_id(), new)  # made once: its record is fresh too
        # a page opened before is now another hub's, and its next save is refused
        self.assertEqual(self.post(address, "/anno-feedback-add", page="a", hub=old, comment="hi"),
                         (409, sys.modules["prh.handler"].OTHER_HUB))

    def test_a_hub_id_that_will_not_decode_is_replaced(self):
        self.assert_a_garbled_id_file_is_replaced("hub-id")

    def test_a_hub_id_record_that_will_not_decode_gets_a_fresh_id(self):
        self.assert_a_garbled_id_file_is_replaced("hub-id.for")

    @unittest.skipUnless(os.path.isdir("/dev/fd"), "needs /dev/fd")
    def test_a_failed_fstat_leaks_no_descriptor(self):
        config = sys.modules["prh.config"]
        real = write(self.root, "real.md", "words")
        before = open_fds()
        with mock.patch.object(config.os, "fstat", side_effect=OSError(errno.EIO, "I/O error")), \
                self.assertRaises(OSError) as raised:
            config.read_text(real)
        self.assertEqual(raised.exception.errno, errno.EIO)
        self.assertEqual(open_fds(), before)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_a_fifo_in_the_audits_or_research_folder_is_not_listed(self):
        address = self.quiet_server()
        write(self.plans, "a/plan.json", {})
        self.state_file("audits/real.json", {"title": "Real audit", "planId": "a"})
        write(self.root, "research/real.md", "# Real notes\n\nWords.\n")
        self.fifo(os.path.join(self.state, "audits", "fifo.json"))
        self.fifo(os.path.join(self.root, "research", "fifo.md"))
        for path, shown in (("/", ("Real audit", "Real notes")), ("/plan/a", ("Real audit",)),
                            ("/docs/real", ("Words.",)), ("/audit/real", ("Real audit",))):
            with self.subTest(path=path):
                status, page = self.get_page(address, path)
                self.assertEqual(status, 200)
                for text in shown:
                    self.assertIn(text, page)
                self.assertNotIn("/audit/fifo", page)
                self.assertNotIn("/docs/fifo", page)
        for path in ("/audit/fifo", "/docs/fifo"):
            self.assertEqual(self.get_status(address, path), 404, path)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_a_plan_json_swapped_for_a_fifo_after_its_check_is_skipped(self):
        loader = sys.modules["prh.loader"]
        write(self.plans, "b/plan.json", {"title": "Steady plan"})
        address = self.quiet_server()
        pjson = self.fifo(os.path.join(self.plans, "a", "plan.json"))
        # the check still sees the regular file a FIFO is then renamed over
        isfile, read, opened = os.path.isfile, loader.read_text, []
        spy = lambda path, *args: opened.append(path) or read(path, *args)
        with mock.patch.object(loader.os.path, "isfile", lambda p: p == pjson or isfile(p)), \
                mock.patch.object(loader, "read_text", spy):
            for path, expected in (("/version?plan=a", 404), ("/plan/a", 404),
                                   ("/version?plan=b", 200), ("/plan/b", 200)):
                self.assertEqual(self.get_status(address, path), expected, path)
            status, index = self.get_page(address, "/")
        self.assertEqual(status, 200)
        self.assertIn("Steady plan", index)
        self.assertEqual(opened.count(pjson), 5)  # each request read it

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_read_text_reads_only_a_regular_file(self):
        config = sys.modules["prh.config"]
        real = write(self.root, "real.md", "a\r\nb\n")
        os.symlink(real, os.path.join(self.root, "link.md"))
        fifo = self.fifo(os.path.join(self.root, "fifo.md"))
        for path in (real, os.path.join(self.root, "link.md")):  # a link is followed, as before
            self.assertEqual(config.read_text(path), "a\nb\n")
            self.assertEqual(config.read_text(path, "utf-8"), "a\nb\n")
        for path in (fifo, self.root, os.devnull):
            for encoding in (None, "utf-8"):
                with self.subTest(path=path, encoding=encoding), self.assertRaises(OSError):
                    within(2, config.read_text, path, encoding)

    def test_unwritable_state_keeps_pages_read_only_and_saves_answered(self):
        write(self.plans, "alpha/plan.json", {"title": "Alpha plan", "docs": ["proposal.md"]})
        write(self.plans, "alpha/proposal.md", "Alpha body.")
        write(self.plans, "team/plan.json", {})
        write(self.plans, "team/plans/leaf/plan.json", {"title": "Leaf plan"})
        write(self.root, "research/notes.md", "# Research notes\n\nfinding one")
        write(self.root, "audits/check.json", {"title": "Audit check", "findings": []})
        serve.CFG["auditsDir"] = os.path.join(self.root, "audits")
        _, port = self.quiet_server()
        makedirs = os.makedirs

        def deny_state(path, *args, **kwargs):
            if path == self.state or path.startswith(self.state + os.sep):
                raise PermissionError("state folder is unwritable")
            return makedirs(path, *args, **kwargs)

        with mock.patch.object(os, "makedirs", side_effect=deny_state):
            for path, text in (("/", "Alpha plan"), ("/plan/alpha", "Alpha body."),
                               ("/hub/team/plan/leaf", "Leaf plan"), ("/audit/check", "Audit check"),
                               ("/docs/notes", "finding one")):
                with self.subTest(path=path):
                    status, _, body = fetch(port, path)
                    self.assertEqual(status, 200)
                    self.assertIn(text, body)
                    self.assertRegex(body, r"<p class='alert alert-warning'[^>]*"
                                           r"style='margin-inline:var\(--space-4\)'>"
                                           r"Notes and verdicts cannot be saved")
                    self.assertIn('data-hub=""', body)
                    if "/plan/" in path:
                        self.assertRegex(body, r"<fieldset class='fs' disabled[^>]*style='[^']*opacity:")
                        self.assertRegex(body, r"<div id='receipt'[^>]*>Notes and verdicts cannot be saved")
                    self.assertNotIn("data-sheet='cut-tray'", body)
                    self.assertNotIn('data-sheet="cut-tray"', body)
                    self.assertNotIn("/assets/sync.js", body)
            for path, body in (("/submit", self.SUBMIT[2]),
                               ("/anno-feedback-add", "page=alpha&comment=a+note"),
                               ("/anno-removed-add", "page=alpha&id=c1&text=a+cut")):
                with self.subTest(path=path):
                    status, _, reply = fetch(port, path, "POST", body=body)
                    self.assertEqual((status, json.loads(reply)),
                                     (500, {"ok": False, "error": "could not save"}))
        self.assertFalse(os.path.exists(self.state))
        self.assertNotIn("Notes and verdicts cannot be saved", fetch(port, "/plan/alpha")[2])

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                     "needs Unix directory permissions")
    def test_existing_read_only_state_keeps_the_plan_readable(self):
        write(self.plans, "alpha/plan.json", {"title": "Alpha plan"})
        _, port = self.quiet_server()
        path = "/plan/alpha"
        self.assertRegex(fetch(port, path)[2], r'data-hub="[0-9a-f]{16}"')
        os.chmod(self.state, 0o555)
        try:
            status, _, page = fetch(port, path)
            self.assertEqual(status, 200)
            self.assertIn("Alpha plan", page)
            self.assertRegex(page, r"<div id='receipt'[^>]*>Notes and verdicts cannot be saved")
            self.assertNotIn("/assets/sync.js", page)
            for route, body in (("/submit", self.SUBMIT[2]),
                                ("/anno-feedback-add", "page=alpha&comment=a+note")):
                status, _, reply = fetch(port, route, "POST", body=body)
                self.assertEqual((status, json.loads(reply)), (500, {"ok": False, "error": "could not save"}))
        finally:
            os.chmod(self.state, 0o700)
        self.assertNotIn("Notes and verdicts cannot be saved", fetch(port, path)[2])

    def test_a_submit_that_cannot_read_the_hub_id_is_answered(self):
        write(self.plans, "alpha/plan.json", {})
        _, port = self.serve_in_process(type("Quiet", (serve.HubHandler,), {"log_message": lambda *args: None}))
        handler = sys.modules["prh.handler"]
        with mock.patch.object(handler, "hub_id", side_effect=PermissionError("hub-id")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            status, _, body = fetch(port, "/submit", "POST", body=json.dumps({"planId": "alpha"}))
        self.assertEqual((status, json.loads(body)), (500, {"ok": False, "error": "could not save"}))
        self.assertEqual(out.getvalue(), "  [feedback] could not save\n")
        self.assertIsNone(serve.get_feedback("alpha"))

    @contextlib.contextmanager
    def failing_once(self, name, error):
        """The handler's next call of name raises error."""
        handler = sys.modules["prh.handler"]
        real, failures = getattr(handler, name), [error]

        def fail_once(*args, **kwargs):
            if failures:
                raise failures.pop()
            return real(*args, **kwargs)

        with mock.patch.object(handler, name, fail_once):
            yield
        self.assertEqual(failures, [])

    SUBMIT = ("/submit", "POST", json.dumps({"planId": "alpha"}))
    VERSION = ("/version?plan=alpha", "GET", None)

    def first_faults(self):
        """(request, call that fails, its error, the status, the reply, the log line) for
        every reply /version and /submit give from an except."""
        write(self.plans, "alpha/plan.json", {})
        named = os.path.join(self.state, "feedback", "alpha-marker.json")
        eio = OSError(errno.EIO, "I/O error", named)
        denied = PermissionError(errno.EACCES, "Permission denied", named)
        unread = sys.modules["prh.state"].UnreadableReview()
        return (
            (self.VERSION, "plan_for_version", eio, 500, "could not read the plans", ""),
            (self.SUBMIT, "load_plans", denied, 400, str(denied), ""),
            (self.SUBMIT, "save_feedback", unread, 500, "could not read the saved review",
             "  [feedback] could not read the saved review\n"),
            (self.SUBMIT, "save_feedback", eio, 500, "could not save", "  [feedback] could not save\n"),
        )

    def test_a_failed_version_or_submit_is_answered_on_a_kept_connection(self):
        faults = self.first_faults()
        address = self.quiet_server()
        for (path, method, sent), call, error, status, reply, line in faults:
            with self.subTest(call=call, error=type(error).__name__):
                conn = http.client.HTTPConnection(*address, timeout=2)
                with contextlib.closing(conn), contextlib.redirect_stdout(io.StringIO()) as out:
                    with self.failing_once(call, error):
                        conn.request(method, path, sent)
                        resp = conn.getresponse()
                        body, sock = resp.read(), conn.sock
                    self.assertEqual((resp.status, json.loads(body)), (status, {"ok": False, "error": reply}))
                    self.assertEqual(out.getvalue(), line)
                    conn.request(method, path, sent)
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 200)
                    self.assertIs(conn.sock, sock)

    def assert_a_failed_reply_logs_no_first_error(self, route):
        faults = [fault for fault in self.first_faults() if fault[0] == route]
        address = self.serve_in_process(serve.HubHandler, quiet_errors=False)
        for (path, method, sent), call, error, status, _, line in faults:
            with self.subTest(call=call, error=type(error).__name__):
                log = io.StringIO()
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    with self.failing_once(call, error), self.failing_reply_once():
                        self.assertEqual(self.cut_off_status(address, path, method, sent), status)
                    self.assert_only_the_write_is_logged(log.getvalue(), self.root)
                    if line:
                        self.assertEqual(log.getvalue().count(line), 1)
                    else:
                        self.assertNotIn("[feedback]", log.getvalue())
                    self.assertEqual(fetch(address[1], path, method, body=sent)[0], 200)

    def test_a_version_500_that_cannot_be_written_logs_no_read_error(self):
        self.assert_a_failed_reply_logs_no_first_error(self.VERSION)

    def test_a_submit_error_that_cannot_be_written_logs_no_first_error(self):
        self.assert_a_failed_reply_logs_no_first_error(self.SUBMIT)

    def test_a_refused_submit_that_cannot_be_written_logs_no_plan_id(self):
        # the refusal quotes the submitted planId, which can hold anything that was pasted
        write(self.plans, "alpha/plan.json", {})
        address = self.serve_in_process(serve.HubHandler, quiet_errors=False)
        for pid, status in (("marker-plan", 400), ("marker-hub/alpha", 404)):
            with self.subTest(pid=pid):
                log = io.StringIO()
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    with self.failing_reply_once():
                        sent = json.dumps({"planId": pid})
                        self.assertEqual(self.cut_off_status(address, "/submit", "POST", sent), status)
                    self.assert_only_the_write_is_logged(log.getvalue(), "marker")
                    self.assertEqual(fetch(address[1], "/submit", "POST", body=self.SUBMIT[2])[0], 200)

    def serve_in_process(self, handler, quiet_errors=True):
        server = serve.HubServer(("127.0.0.1", 0), handler)
        if quiet_errors:
            server.handle_error = lambda *args: None  # the stdlib's traceback for an unanswered request
        self.addCleanup(server.server_close)
        # shutdown() waits for the next poll, which is half a second away by default
        loop = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        self.not_readers.add(loop)
        loop.start()
        self.addCleanup(server.shutdown)
        return server.server_address

    def test_a_reply_nobody_reads_holds_up_no_other_request(self):
        write(self.plans, "alpha/plan.json", {"mockups": ["big.html"]})
        write(self.plans, "alpha/big.html", "<p>" + "x" * (16 << 20))
        address = self.serve_in_process(type("Quiet", (serve.HubHandler,), {
            "timeout": 5, "log_message": lambda *args: None}))
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.connect(address)
        sock.sendall(b"GET /mock/alpha/-/big.html HTTP/1.1\r\nHost: x\r\n\r\n")
        sock.recv(1)  # the reply has started, and stalls once the buffers are full
        time.sleep(0.2)
        started = time.perf_counter()
        conn = http.client.HTTPConnection(*address, timeout=4)
        with contextlib.closing(conn):
            conn.request("GET", "/plan/alpha")
            self.assertEqual(conn.getresponse().status, 200)
        self.assertLess(time.perf_counter() - started, 1)

    def test_a_slow_render_holds_up_no_other_request(self):
        write(self.plans, "alpha/plan.json", {})
        handler = sys.modules["prh.handler"]
        address = self.serve_in_process(type("Quiet", (serve.HubHandler,), {
            "timeout": 5, "log_message": lambda *args: None}))
        entered, release, render = threading.Event(), threading.Event(), handler.render_plan

        def paused(*args, **kwargs):
            entered.set()
            release.wait(5)
            return render(*args, **kwargs)

        statuses = []

        def get(path, out):
            conn = http.client.HTTPConnection(*address, timeout=4)
            with contextlib.closing(conn):
                conn.request("GET", path)
                out.append(conn.getresponse().status)

        with mock.patch.object(handler, "render_plan", paused):
            page = threading.Thread(target=get, args=("/plan/alpha", statuses))
            page.start()
            self.addCleanup(page.join)
            self.addCleanup(release.set)
            self.assertTrue(entered.wait(3))
            polled = []
            get("/version?plan=alpha", polled)  # answered while the page is still rendering
            self.assertEqual((polled, statuses), ([200], []))
            release.set()
            page.join()
        self.assertEqual(statuses, [200])

    def get_status(self, address, path):
        conn = http.client.HTTPConnection(*address, timeout=2)
        with contextlib.closing(conn):
            conn.request("GET", path)
            return conn.getresponse().status

    def quiet_server(self):
        return self.serve_in_process(type("Quiet", (serve.HubHandler,), {
            "timeout": 5, "log_message": lambda *args: None}))

    def test_a_doc_name_no_file_can_have_is_left_out(self):
        address = self.quiet_server()
        write(self.plans, "a/doc.md", "# Doc")
        for name in ("bad\0.md", "bad\ud800.md"):
            write(self.plans, "a/plan.json", json.dumps({"docs": ["doc.md", name]}))
            self.assertEqual((self.get_status(address, "/plan/a"), self.get_status(address, "/version?plan=a")),
                             (200, 200), ascii(name))

    def test_a_mockup_with_a_lone_surrogate_does_not_drop_the_page(self):
        write(self.plans, "a/plan.json", {
            "mockups": ["bad\ud800.html", "good.html"],
            "decisions": [{"id": "d", "options": [{"label": "Choice", "preview": "bad\udcff.html"}]}]})
        write(self.plans, "a/good.html", "<p>Good mockup</p>")
        _, port = self.quiet_server()
        status, _, page = fetch(port, "/plan/a")
        self.assertEqual(status, 200)
        self.assertIn("/mock/a/-/good.html", page)
        self.assertEqual(page.count("<iframe "), 1)

    def test_version_follows_hidden_documents_mockups_previews_and_review_snapshots(self):
        write(self.plans, "a/plan.json", {
            "kind": "review", "docs": ["docs/own.md", {"path": "a.txt", "after": ".review/a.txt"}],
            "mockups": [{"file": "unused/../.mock/main.html"}],
            "decisions": [{"id": "d", "options": [{"label": "Choice", "preview": "/.mock/choice.html"}]}]})
        doc = write(self.plans, "a/.draft/own.md", "# Hidden document")
        snap = write(self.plans, "a/.review/a.txt", "Review snapshot")
        first = write(self.plans, "a/.mock/main.html", "<p>Main</p>")
        choice = write(self.plans, "a/.mock/choice.html", "<p>Choice</p>")
        os.symlink(".draft", os.path.join(self.plans, "a/docs"))
        _, port = self.quiet_server()
        _, _, page = fetch(port, "/plan/a")
        for word in ("Hidden document", "Review snapshot", "/mock/a/-/.mock/choice.html"):
            self.assertIn(word, page)
        self.assertEqual(fetch(port, "/mock/a/-/.mock/main.html")[0], 200)
        for path in (doc, snap, first, choice):
            with self.subTest(path=os.path.basename(path)):
                version = fetch(port, "/version?plan=a")[2]
                old = read(path)
                os.unlink(path)
                removed = fetch(port, "/version?plan=a")[2]
                self.assertNotEqual(removed, version)
                write(os.path.dirname(path), os.path.basename(path), old + "\n")
                added = fetch(port, "/version?plan=a")[2]
                self.assertNotEqual(added, removed)
                write(os.path.dirname(path), os.path.basename(path), old + "\nEdit")
                self.assertNotEqual(fetch(port, "/version?plan=a")[2], added)

    def test_version_ignores_unlisted_unreadable_and_non_regular_plan_files(self):
        write(self.plans, "a/plan.json", {"docs": ["linked.md", "gone.md", "pipe.md", "no-read.md", "bad\0.md"]})
        outside = write(self.root, "outside/doc.md", "Outside")
        write(self.plans, "a/notes.md", "Unlisted")
        unreadable = write(self.plans, "a/no-read.md", "Unreadable")
        folder = os.path.join(self.plans, "a")
        os.symlink(outside, os.path.join(folder, "linked.md"))
        os.symlink("missing", os.path.join(folder, "gone.md"))
        if hasattr(os, "mkfifo"):
            os.mkfifo(os.path.join(folder, "pipe.md"))
        _, port = self.quiet_server()
        can_deny = not hasattr(os, "geteuid") or os.geteuid() != 0
        if can_deny:
            os.chmod(unreadable, 0)
        status, _, version = fetch(port, "/version?plan=a")
        self.assertEqual(status, 200)
        write(os.path.dirname(outside), "doc.md", "Changed outside")
        write(folder, "notes.md", "Changed unlisted")
        if can_deny:
            os.utime(unreadable, None)
        self.assertEqual(fetch(port, "/version?plan=a")[2], version)

    def test_version_follows_the_openspec_proposal_used_to_infer_the_title(self):
        proposal = "openspec/changes/demo/proposal.md"
        write(self.root, "openspec/changes/demo/plan.json", {"docs": ["tasks.md"]})
        write(self.root, proposal, "# First title\n\nA tagline.")
        serve.CFG["source"] = "openspec"
        loader = sys.modules["prh.loader"]
        with mock.patch.object(loader, "REPO", self.root):
            _, port = self.quiet_server()
            self.assertIn("First title", fetch(port, "/plan/demo")[2])
            status, _, version = fetch(port, "/version?plan=demo")
            self.assertEqual(status, 200)
            write(self.root, proposal, "# Revised title\n\nA tagline.")
            self.assertIn("Revised title", fetch(port, "/plan/demo")[2])
            self.assertNotEqual(fetch(port, "/version?plan=demo")[2], version)

    def test_contained_file_refuses_an_unencodable_name_during_realpath(self):
        markdown = sys.modules["prh.markdown"]
        folder = os.path.join(self.plans, "a")
        write(folder, "previews/good.html", "<p>Good mockup</p>")
        os.symlink("previews", os.path.join(folder, "linked"))
        bad = "linked/bad\ud800.html"
        realpath = os.path.realpath

        def rejecting(path, *args, **kwargs):
            if path == os.path.join(folder, bad):
                # Python versions differ in whether realpath surfaces this.
                os.fsencode(path)
            return realpath(path, *args, **kwargs)

        with mock.patch.object(os.path, "realpath", rejecting):
            self.assertIsNone(markdown.contained_file(folder, bad))
            self.assertIsNotNone(markdown.contained_file(folder, "linked/good.html"))

    def asset_poll(self, port):
        """Poll after the asset cache expires, with no real delay."""
        assets = sys.modules["prh.hub_assets"]
        self.asset_time = getattr(self, "asset_time", time.monotonic()) + 2
        with mock.patch.object(assets, "monotonic", return_value=self.asset_time):
            return fetch(port, "/version?plan=a")

    def test_version_follows_a_case_insensitive_asset_alias(self):
        write(self.plans, "a/plan.json", {"docs": ["own.md"]})
        write(self.plans, "a/own.md", "![Fold](/hub-assets/fold.svg)\n\n"
              "![Dots](/hub-assets/...svg?inline)\n\n![Link](/hub-assets/other.svg?inline)")
        folded = write(self.root, "assets/fold.ſvg", SVG)
        dots = write(self.root, "assets/...SVG", SVG)
        hidden = write(self.root, "assets/sub/.svg", SVG)
        os.symlink("sub/.svg", os.path.join(self.root, "assets", "OTHER.SVG"))
        if not os.path.isfile(os.path.join(self.root, "assets", "fold.svg")):
            self.skipTest("this volume distinguishes s from long s")
        _, port = self.quiet_server()
        self.assertEqual(fetch(port, "/hub-assets/fold.svg")[0], 200)
        self.assertEqual(fetch(port, "/plan/a")[2].count("<figure class='md-svg'>"), 3)
        for path in (folded, dots, hidden):
            with self.subTest(path=os.path.basename(path)):
                version = self.asset_poll(port)[2]
                write(os.path.dirname(path), os.path.basename(path), SVG + "\n")
                self.assertNotEqual(self.asset_poll(port)[2], version)

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                     "needs Unix directory permissions")
    def test_assets_work_through_a_search_only_parent(self):
        write(self.plans, "a/plan.json", {"docs": ["own.md"]})
        write(self.plans, "a/own.md", "![Diagram](/hub-assets/i.svg)")
        write(self.root, "assets/i.svg", SVG)
        _, port = self.quiet_server()
        before = self.asset_poll(port)[2]
        os.chmod(self.root, 0o311)
        self.addCleanup(os.chmod, self.root, 0o700)
        self.assertEqual(fetch(port, "/hub-assets/i.svg")[0], 200)
        self.assertIn("<figure class='md-svg'>", fetch(port, "/plan/a")[2])
        self.assertEqual(self.asset_poll(port)[2], before)

    @unittest.skipUnless(os.scandir in os.supports_fd, "needs descriptor-relative directories")
    def test_deep_assets_work_under_a_256_descriptor_limit(self):
        rel = "d/" * 300 + "i.svg"
        write(self.root, "assets/" + rel, SVG)
        result = subprocess.run([sys.executable, "-c", """
import os
import resource
import sys
from prh.config import CFG
from prh.hub_assets import monotonic, read_hub_asset
from prh.loader import plan_version
from unittest import mock

root, rel = sys.argv[1:]
resource.setrlimit(resource.RLIMIT_NOFILE, (256, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
CFG["plansDir"] = os.path.join(root, "plans")
assert read_hub_asset(rel)[0] == ".svg"
plan = {"_dir": os.path.join(root, "plans", "a")}
before = plan_version(plan)
os.unlink(os.path.join(root, "assets", rel))
with mock.patch("prh.hub_assets.monotonic", return_value=monotonic() + 2):
    assert plan_version(plan) != before
""", self.root, rel], cwd=HERE, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_version_follows_inline_svg_named_dot_dot_svg_or_linked_to_dot_svg(self):
        write(self.plans, "a/plan.json", {"docs": ["own.md"]})
        write(self.plans, "a/own.md", "![dots](/hub-assets/..svg?inline)\n\n![link](/hub-assets/icon.svg?inline)")
        first = write(self.root, "assets/..svg", SVG)
        second = write(self.root, "assets/sub/.svg", SVG)
        os.symlink("sub/.svg", os.path.join(self.root, "assets", "icon.svg"))
        _, port = self.quiet_server()
        self.assertEqual(fetch(port, "/plan/a")[2].count("<figure class='md-svg'>"), 2)
        for path in (first, second):
            with self.subTest(path=os.path.basename(path)):
                version = self.asset_poll(port)[2]
                write(os.path.dirname(path), os.path.basename(path), SVG + "\n")
                self.assertNotEqual(self.asset_poll(port)[2], version)

    @unittest.skipUnless(os.scandir in os.supports_fd, "needs descriptor-relative directory traversal")
    def test_version_does_not_scan_an_asset_root_swapped_for_an_outside_link(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/own.png", "inside")
        outside = os.path.dirname(write(self.root, "outside/other.png", "outside"))
        assets = os.path.join(self.root, "assets")
        _, port = self.quiet_server()
        with_assets = self.asset_poll(port)[2]
        opened, scanned = [], []
        real_open, real_scandir = os.open, os.scandir

        def swap_at_open(path, flags, *args, **kwargs):
            if os.path.basename(path) == "assets" and not opened:
                opened.append(path)
                os.rename(assets, assets + "-old")
                os.symlink(outside, assets)
            return real_open(path, flags, *args, **kwargs)

        def track_scan(path):
            st = os.fstat(path) if isinstance(path, int) else os.stat(path)
            scanned.append(st)
            return real_scandir(path)

        with mock.patch.object(os, "open", swap_at_open), mock.patch.object(os, "scandir", track_scan):
            status, _, version = self.asset_poll(port)
        self.assertEqual(status, 200)
        self.assertTrue(opened, "the poll never attempted to open the assets directory")
        self.assertFalse(any(os.path.samestat(st, os.stat(outside)) for st in scanned))
        self.assertNotEqual(version, with_assets)
        self.assertEqual(version, self.asset_poll(port)[2])

    def test_version_follows_asset_additions_and_removals_and_ignores_unservable_assets(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/plain.txt", "not served")
        outside = write(self.root, "outside/lost.svg", SVG)
        os.symlink(outside, os.path.join(self.root, "assets", "lost.svg"))
        _, port = self.quiet_server()
        version = self.asset_poll(port)[2]
        art = write(self.root, "assets/.draft/sub/chart.svg", SVG)
        with_art = self.asset_poll(port)[2]
        self.assertNotEqual(with_art, version)
        write(self.root, "assets/plain.txt", "changed")
        write(self.root, "outside/lost.svg", SVG + "\n")
        self.assertEqual(self.asset_poll(port)[2], with_art)
        os.unlink(art)
        self.assertEqual(self.asset_poll(port)[2], version)

    def swap_asset_during_read(self, replacement):
        asset = write(self.root, "assets/i.svg", SVG)
        _, port = self.quiet_server()
        self.assertEqual(fetch(port, "/hub-assets/i.svg")[0], 200)
        real_open = os.open
        swapped, opened = [], []

        def swap_before_open(path, flags, *args, **kwargs):
            candidate = path == "i.svg" and kwargs.get("dir_fd") is not None
            if candidate and not swapped:
                os.replace(replacement, asset)
                swapped.append(asset)
            fd = real_open(path, flags, *args, **kwargs)
            if candidate:
                opened.append(os.fstat(fd))
            return fd

        with mock.patch.object(os, "open", swap_before_open):
            self.assertEqual(fetch(port, "/hub-assets/i.svg")[0], 404)
        self.assertEqual(swapped, [asset])
        return opened

    @unittest.skipUnless(os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"),
                         "needs descriptor-relative no-follow opens")
    def test_asset_file_swapped_for_an_outside_link_is_never_opened(self):
        outside = write(self.root, "outside/i.svg", SVG)
        replacement = os.path.join(self.root, "replacement.svg")
        os.symlink(outside, replacement)
        self.assertEqual(self.swap_asset_during_read(replacement), [])

    @unittest.skipUnless(os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"),
                         "needs descriptor-relative no-follow opens")
    def test_asset_file_swapped_for_a_different_regular_file_is_refused(self):
        replacement = write(self.root, "assets/replacement.svg", SVG + "\n")
        st = os.stat(replacement)
        opened = self.swap_asset_during_read(replacement)
        self.assertEqual(len(opened), 1)
        self.assertTrue(os.path.samestat(opened[0], st))

    def test_version_follows_a_retargeted_asset_directory_link(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/first/i.svg", SVG)
        write(self.root, "assets/second/i.svg", SVG + "\n")
        link = os.path.join(self.root, "assets/current")
        os.symlink("first", link)
        _, port = self.quiet_server()
        before = self.asset_poll(port)[2]
        os.unlink(link)
        os.symlink("second", link)
        self.assertNotEqual(self.asset_poll(port)[2], before)

    def test_concurrent_version_polls_share_one_asset_scan(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/i.png", "image")
        _, port = self.quiet_server()
        assets = sys.modules["prh.hub_assets"]
        handler = sys.modules["prh.handler"]
        barrier = threading.Barrier(2)
        plan_version = handler.plan_version
        asset_type = assets._asset_type

        def start_together(plan):
            barrier.wait(timeout=2)
            return plan_version(plan)

        def count_asset(*args):
            time.sleep(0.05)  # overlap the requests even when the asset tree is tiny
            return asset_type(*args)

        with mock.patch.object(handler, "plan_version", side_effect=start_together), \
                mock.patch.object(assets, "_asset_type", side_effect=count_asset) as scanned, \
                concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(fetch, port, "/version?plan=a") for _ in range(2)]
            replies = [request.result() for request in requests]
        self.assertEqual([reply[0] for reply in replies], [200, 200])
        self.assertEqual(replies[0][2], replies[1][2])
        self.assertEqual(scanned.call_count, 1)

    def test_asset_edit_is_seen_on_the_first_poll_at_the_two_second_expiry(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/i.png", "original")
        _, port = self.quiet_server()
        assets = sys.modules["prh.hub_assets"]
        with mock.patch.object(assets, "monotonic", return_value=100) as now:
            before = fetch(port, "/version?plan=a")[2]
            write(self.root, "assets/i.png", "edited image")
            now.return_value = 101.999
            self.assertEqual(fetch(port, "/version?plan=a")[2], before)
            now.return_value = 102
            self.assertNotEqual(fetch(port, "/version?plan=a")[2], before)

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                     "needs Unix directory permissions")
    def test_unlistable_asset_folders_warn_at_most_once_a_minute(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/sub/i.png", "image")
        _, port = self.quiet_server()
        assets = sys.modules["prh.hub_assets"]
        warning = "asset folder could not be opened or listed"
        with mock.patch.object(assets, "monotonic", return_value=time.monotonic()) as now, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            for index, folder in enumerate(("assets/sub", "assets"), 1):
                with self.subTest(folder=folder):
                    path = os.path.join(self.root, folder)
                    os.chmod(path, 0o311)
                    self.addCleanup(os.chmod, path, 0o755)
                    self.assertEqual(fetch(port, "/version?plan=a")[0], 200)
                    self.assertEqual(fetch(port, "/hub-assets/sub/i.png")[0], 404)
                    now.return_value += 3  # the next scan also finds the denied folder
                    self.assertEqual(fetch(port, "/version?plan=a")[0], 200)
                    self.assertEqual(out.getvalue().count(warning), index)
                    os.chmod(path, 0o755)
                    now.return_value += 60

    def test_slow_asset_scan_gets_two_seconds_of_cache_after_finishing(self):
        write(self.plans, "a/plan.json", {})
        write(self.root, "assets/i.png", "original")
        _, port = self.quiet_server()
        assets = sys.modules["prh.hub_assets"]
        scan = assets._asset_versions
        clock = [100]

        def slow_scan(*args):
            yield from scan(*args)
            clock[0] += 3

        with mock.patch.object(assets, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(assets, "_asset_versions", side_effect=slow_scan) as scanned:
            before = fetch(port, "/version?plan=a")[2]
            write(self.root, "assets/i.png", "edited image")
            clock[0] = 104.999
            self.assertEqual(fetch(port, "/version?plan=a")[2], before)
            scanned.assert_called_once()
            clock[0] = 105
            self.assertNotEqual(fetch(port, "/version?plan=a")[2], before)
            self.assertEqual(scanned.call_count, 2)

    def test_asset_cache_is_scoped_to_the_hub_and_directory_identity(self):
        path = write(self.plans, "a/plan.json", {})
        plan = {"_dir": os.path.dirname(path)}
        loader = sys.modules["prh.loader"]
        assets = sys.modules["prh.hub_assets"]
        write(self.root, "assets/i.png", "original")
        alternate_plans = os.path.join(self.root, "other-plans")
        os.mkdir(alternate_plans)
        with mock.patch.object(assets, "monotonic", return_value=100):
            original = loader.plan_version(plan)
            write(self.root, "assets/i.png", "edited")
            with mock.patch.dict(serve.CFG, plansDir=alternate_plans):
                edited = loader.plan_version(plan)
                self.assertNotEqual(edited, original)
                os.rename(os.path.join(self.root, "assets"), os.path.join(self.root, "retired-assets"))
                write(self.root, "assets/i.png", "replacement root")
                self.assertNotEqual(loader.plan_version(plan), edited)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_metadata_that_is_no_file_is_never_opened(self):
        # opening a FIFO waits for a writer: optional OpenSpec metadata like that is passed over
        write(self.root, "openspec/changes/demo/proposal.md", "# Demo")
        fifo = os.path.join(self.root, "openspec", "changes", "demo", "plan.json")
        os.mkfifo(fifo)

        def unblock():  # frees a server thread stuck opening it, should this fail
            try:
                fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return
            os.write(fd, b"{}")
            os.close(fd)

        self.addCleanup(unblock)
        serve.CFG["source"] = "openspec"
        loader = sys.modules["prh.loader"]
        with mock.patch.object(loader, "REPO", self.root):
            address = self.quiet_server()
            self.assertEqual(self.get_status(address, "/version?plan=demo"), 200)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs folder permissions")
    def test_an_unreadable_plans_folder_gets_an_answer(self):
        address = self.quiet_server()
        os.chmod(self.plans, 0)
        self.addCleanup(os.chmod, self.plans, 0o700)
        self.assertEqual(self.get_status(address, "/version?plan=a"), 500)

    def post(self, address, path, **fields):
        conn = http.client.HTTPConnection(*address, timeout=3)
        with contextlib.closing(conn):
            conn.request("POST", path, urllib.parse.urlencode(fields))
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())

    def test_a_filesystem_timeout_is_answered_like_any_storage_error(self):
        # on Python 3.10 and later socket.timeout is TimeoutError, which a state
        # folder on a network mount can raise too: it is a storage error all the same
        address = self.serve_in_process(type("Quiet", (serve.HubHandler,), {"log_message": lambda *args: None}))
        handler = sys.modules["prh.handler"]
        stalled = mock.Mock(side_effect=TimeoutError(60, "timed out", "/state/annotations/alpha-marker.jsonl"))
        routes = (("/anno-feedback-add", "append_annotation", dict(comment="marker words")),
                  ("/anno-feedback-remove", "remove_annotation", dict(id="fb_marker")),
                  ("/anno-feedback-edit", "edit_annotation", dict(id="fb_marker", text="marker words")),
                  ("/anno-removed-add", "_append_removed_event", dict(id="r_marker", text="marker words")),
                  ("/anno-removed-undo", "_append_removed_event", dict(id="r_marker")),
                  ("/anno-removed-edit", "_append_removed_event", dict(id="r_marker", reason="marker")),
                  ("/anno-removed-add", "load_removed", dict(id="r_marker2", text="marker words")),
                  ("/anno-feedback-add", "hub_id", dict(comment="marker words")))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            for path, call, fields in routes:
                with self.subTest(path=path, call=call), mock.patch.object(handler, call, stalled):
                    self.assertEqual(self.post(address, path, page="alpha-marker", **fields),
                                     (500, {"ok": False, "error": "could not save"}))
        self.assertEqual(out.getvalue(), "  [annotation] could not save\n" * len(routes))

    def test_a_reply_that_cannot_be_written_is_never_sent_twice(self):
        import errno
        for error in (BrokenPipeError(errno.EPIPE, "broken pipe"),
                      ConnectionResetError(errno.ECONNRESET, "reset"),
                      OSError(errno.ENOTCONN, "not connected")):  # a transport error as a plain OSError
            sent = []

            class Failing(serve.HubHandler):
                log_message = lambda *args: None

                def send_response(self, code, message=None):
                    sent.append(code)
                    super().send_response(code, message)

                def flush_headers(self, error=error):
                    raise error

            address = self.serve_in_process(Failing)
            out = io.StringIO()
            with self.subTest(error=type(error).__name__), contextlib.redirect_stdout(out):
                with self.assertRaises((http.client.HTTPException, OSError)):
                    self.post(address, "/anno-feedback-add", page="alpha", comment="hi")
                self.assertEqual(sent, [200])
                self.assertNotIn("could not save", out.getvalue())
                self.assertEqual(len(serve.load_annotations("alpha")), 1)
            os.remove(serve.annotation_path("alpha"))

    def test_a_reader_never_sees_half_an_append(self):
        state = sys.modules["prh.state"]
        halfway, resume = threading.Event(), threading.Event()

        class SlowFile(io.StringIO):
            def __init__(self, real):
                super().__init__()
                self.real = real

            def __exit__(self, *exc):
                text = self.getvalue()
                self.real.write(text[:len(text) // 2])
                self.real.flush()
                halfway.set()
                resume.wait(2)
                self.real.write(text[len(text) // 2:])
                self.real.close()

        def slow_open(path, mode="r", **kw):
            real = open(path, mode, **kw)
            return SlowFile(real) if mode in ("a", "w") else real

        for write_one, read_all in (
                (lambda: state.append_annotation("a/b", {"id": "n2", "text": "two"}), serve.load_annotations),
                (lambda: state._append_removed_event("a/b", {"op": "add", "id": "c2", "text": "two"}),
                 serve.load_removed)):
            with self.subTest(log=read_all.__name__):
                halfway.clear()
                resume.clear()
                # the first write under a nested key also copies its legacy flattened log
                legacy = "annotations/a_b.jsonl" if read_all is serve.load_annotations else "annotations-removed/a_b.jsonl"
                self.state_file(legacy, jsonl({"op": "add", "id": "1", "srckey": "a/b", "text": "one"}))
                state.open = slow_open
                self.addCleanup(vars(state).pop, "open", None)
                writer = threading.Thread(target=write_one)
                writer.start()
                self.assertTrue(halfway.wait(2))
                del state.open
                seen = []
                reader = threading.Thread(target=lambda: seen.append(len(read_all("a/b"))))
                reader.start()
                reader.join(0.2)
                resume.set()
                writer.join()
                reader.join()
                self.assertEqual(seen, [2])


def spawn(root, *flags, env_extra=None, log_name="server.log", script=SERVE):
    """Start serve.py (or script) on a free port; (process, log path)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_HUB_")}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"  # the log holds every line written before a kill
    env.update(env_extra or {})
    log = os.path.join(root, log_name)
    with open(log, "wb") as out:
        proc = subprocess.Popen(
            [sys.executable, script, "--port", "0", "--plans", os.path.join(root, "plans"),
             "--state", os.path.join(root, "state"), "--source", "generic"] + list(flags),
            env=env, stdout=out, stderr=subprocess.STDOUT)
    return proc, log


def stop_server(proc):
    """Kill and reap a server so it does not outlive its test, retrying what fails a
    bounded number of times, then raise the first error there was."""
    errors = []

    def worked(step, **kw):
        try:
            step(**kw)
            return True
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(exc)
            return False

    if not any(worked(proc.kill) for _ in range(3)):  # any stops at the first success
        worked(proc.terminate)
    if not worked(proc.wait, timeout=3):  # reaped whatever kill did; one more round
        worked(proc.kill)
        worked(proc.wait, timeout=3)
    if errors:
        raise errors[0]


def launch(case, root, *flags, env_extra=None, script=SERVE):
    """A running server, stopped when the test ends; (process, port, log path)."""
    proc, log = spawn(root, *flags, env_extra=env_extra, script=script)
    case.addCleanup(stop_server, proc)
    deadline = time.time() + 5
    while True:
        # the server picks its port and prints it once it is listening, and the
        # blank line after the links ends the start-up message
        output = read(log)
        listening = re.search(r"running on [\d.]+:(\d+)\n[\s\S]*  HUB [\s\S]*\n\n", output)
        if listening:
            return proc, int(listening.group(1)), log
        if proc.poll() is not None or time.time() > deadline:
            case.fail("server did not start:\n" + output)
        time.sleep(0.005)


def fetch(port, path, method="GET", headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    with contextlib.closing(conn):
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8", "replace")


class HttpSmoke(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="prh-http-")
        self.addCleanup(shutil.rmtree, self.root, True)
        build_project(self.root)
        self.state = os.path.join(self.root, "state")
        _, self.port, self.log = launch(self, self.root, "--host", "127.0.0.1", "--token", TOKEN)

    def request(self, method, path, body=None, headers=None, auth=True):
        headers = dict(headers or {})
        if auth:
            headers.setdefault("Cookie", f"prh_token={TOKEN}")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        with contextlib.closing(conn):
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8")

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def fetch(self, path, headers=None, auth=True):
        """Like get, with the body as the bytes that came over the wire."""
        headers = dict(headers or {})
        if auth:
            headers.setdefault("Cookie", f"prh_token={TOKEN}")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        with contextlib.closing(conn):
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()

    def connect(self, data=b""):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.addCleanup(sock.close)
        sock.sendall(data)
        return sock

    def cookie(self):
        return b"Cookie: prh_token=" + TOKEN.encode() + b"\r\n"

    def page(self, path):
        status, _, body = self.get(path)
        self.assertEqual(status, 200, path)
        return body

    def get_json(self, path):
        return json.loads(self.page(path))

    def test_review_verdict_keeps_the_generation_that_the_form_showed(self):
        import review_branch
        from test_review import GeneratorTests, run_git

        repo = os.path.join(self.root, "repo")
        plans = os.path.join(self.root, "plans")
        os.mkdir(repo)
        GeneratorTests.build_repo(repo)
        review_branch.build_review(repo, "main", "t3/feature", None, plans)
        path, key = "/plan/t3-feature", "t3-feature"
        head = run_git(repo, "rev-parse", "t3/feature").strip()
        base = run_git(repo, "rev-parse", "main").strip()
        shown = {"reviewGeneration": head, "reviewHeadSha": head, "reviewBaseSha": base}
        old_tab = self.page(path)
        for name, value in shown.items():
            self.assertIn(f"name='{name}' value='{value}'", old_tab)

        # Legacy submissions lack provenance and cannot count for dispatch.
        self.assertEqual(self.submit({"planId": key, "verdict": "approve"})[0], 200)
        self.assertFalse(self.get_json("/feedback")[key]["reviewMatchesCurrent"])
        status, body = self.submit({"planId": key, "verdict": "approve", **shown})
        self.assertEqual(status, 200)
        rev = json.loads(body)["rev"]
        old_version = self.get_json(f"/version?plan={key}")

        review_branch.build_review(repo, "main", "t3/feature", None, plans)
        identical = self.get_json("/feedback")[key]
        self.assertNotEqual(identical["currentReviewGeneration"], head)
        self.assertTrue(identical["reviewMatchesCurrent"])
        self.assertNotIn("Given on", self.page(path))
        self.assertNotEqual(old_version, self.get_json(f"/version?plan={key}"))

        run_git(repo, "update-ref", "refs/heads/main", "main^")
        new_base = run_git(repo, "rev-parse", "main").strip()
        review_branch.build_review(repo, "main", "t3/feature", None, plans)
        base_notice = f"Given against base {base[:7]}; the base is now {new_base[:7]}."
        moved_base = self.get_json("/feedback")[key]
        self.assertFalse(moved_base["reviewMatchesCurrent"])
        self.assertEqual(moved_base["reviewRevisionNotice"], base_notice)
        self.assertIn(base_notice, self.page(path))
        self.assertNotIn("Given on head", self.page(path))

        run_git(repo, "update-ref", "refs/heads/t3/feature", new_base)
        review_branch.build_review(repo, "main", "t3/feature", None, plans)
        head_notice = f"Given on head {head[:7]}; the head is now {new_base[:7]}."
        notice = head_notice + " " + base_notice
        status, body = self.submit({"planId": key, "verdict": "hold", "rev": rev, **shown})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["reviewRevisionNotice"], notice)
        saved = self.get_json("/feedback")[key]
        self.assertEqual(saved["verdict"], "hold")
        self.assertEqual({name: saved[name] for name in shown}, shown)
        self.assertEqual((saved["currentReviewHeadSha"], saved["currentReviewBaseSha"]), (new_base, new_base))
        self.assertFalse(saved["reviewMatchesCurrent"])
        self.assertIn(notice, self.page(path))
        self.assertEqual(self.submit({"planId": key, "reviewGeneration": []})[0], 400)
        self.assertEqual(self.submit({"planId": key, "reviewHeadSha": "a" * 32})[0], 400)

    def submit(self, data, **kw):
        status, _, body = self.request("POST", "/submit", json.dumps(data),
                                       {"Content-Type": "application/json"}, **kw)
        return status, body

    def form(self, path, **fields):
        status, _, body = self.request("POST", path, urllib.parse.urlencode(fields),
                                       {"Content-Type": "application/x-www-form-urlencoded"})
        return status, json.loads(body)

    def assert_404(self, *paths):
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)

    def cookie_header(self, value=TOKEN):
        return {"Cookie": "prh_token=" + value}

    def test_token(self):
        for path in ("/", "/feedback", "/?token=wrong", "/plan/alpha", "/assets/hub.css",
                     "/_styleguide", "/healthz/x", "/healthzz"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path, auth=False)[0], 401)
        self.assertEqual(self.submit({"planId": "alpha"}, auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/anno-removed-undo", "page=alpha&id=c", auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/healthz", "", auth=False)[0], 401)
        status, headers, _ = self.get(f"/?token={TOKEN}", auth=False)
        self.assertEqual((status, headers["Location"]), (302, "/"))
        self.assertEqual(headers["Set-Cookie"],
                         f"prh_token={TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=7776000")
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertEqual(self.get("/plan/alpha", auth=False, headers={"Cookie": cookie})[0], 200)
        # a POST with the token is served as before, not redirected
        self.assertEqual(self.request("POST", f"/submit?token={TOKEN}", '{"planId": "alpha"}',
                                      auth=False)[0], 200)

    def test_a_new_token_signs_a_kept_cookie_out(self):
        cookie = self.get(f"/?token={TOKEN}", auth=False)[1]["Set-Cookie"].split(";")[0]
        _, port, _ = launch(self, self.root, "--host", "127.0.0.1", "--token", "new-" + TOKEN)
        self.assertEqual(fetch(port, "/", headers={"Cookie": cookie})[0], 401)

    def test_token_redirect_keeps_the_rest_of_the_url(self):
        for path, clean in (
                (f"/plan/alpha?token={TOKEN}", "/plan/alpha"),
                (f"/plan/alpha?x=1&token={TOKEN}&y=a%20b+c&z=", "/plan/alpha?x=1&y=a%20b+c&z="),
                (f"/anno-feedback?page=team%2Fleaf&token={TOKEN}", "/anno-feedback?page=team%2Fleaf"),
                (f"/hub/team/?%74oken={TOKEN}&token=again", "/hub/team/"),
                (f"/healthz?token={TOKEN}", "/healthz"),
                (f"/?a=1;b=%3B&token={TOKEN}&c;d", "/?a=1;b=%3B&c;d"),
                (f"/missing;p?token={TOKEN}", "/missing;p")):
            with self.subTest(path=path):
                status, headers, body = self.get(path, auth=False)
                self.assertEqual((status, headers["Location"], body), (302, clean, ""))
        # a stale cookie from before a rotation is replaced by the new link
        self.assertEqual(self.get(f"/?token={TOKEN}", auth=False, headers=self.cookie_header("old"))[0], 302)

    def test_token_redirect_stays_on_this_host(self):
        for path in ("//evil.example/x", "///evil.example", "/\\evil.example", "/\\/evil.example",
                     "http://evil.example//elsewhere.example"):
            with self.subTest(path=path):
                status, headers, _ = self.get(f"{path}?token={TOKEN}", auth=False)
                self.assertEqual(status, 302)
                self.assertRegex(headers["Location"], r"^/(?![/\\])")

    def test_wrong_token_gets_no_redirect_and_no_cookie(self):
        for path in ("/?token=wrong", f"/?token={TOKEN}x", "/?token=%C3%A9", "/?token=",
                     f"/?token=wrong&token={TOKEN}", f"/?token=&token={TOKEN}",
                     f"/?token&token={TOKEN}", f"/?x=1;token={TOKEN}", f"/?token={TOKEN};x=1",
                     "/plan/alpha?token=s3cre"):
            with self.subTest(path=path):
                status, headers, body = self.get(path, auth=False)
                self.assertEqual(status, 401)
                self.assertNotIn("Location", headers)
                self.assertNotIn("Set-Cookie", headers)
                self.assertIn("<a href=''>Continue to the hub</a>", body)
                self.assertNotIn(TOKEN, body)
        # a good cookie still wins over a wrong ?token=, with nothing re-set
        status, headers, _ = self.get("/?token=wrong")
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", headers)

    def test_cookie_header(self):
        for header, expected in ((f'other={{"a": 1}}; prh_token={TOKEN}; x', 200),
                                 (f"prh_token=stale; prh_token={TOKEN}", 200),
                                 (f'prh_token="{TOKEN}"', 200), ('prh_token="wrong"', 401),
                                 (f'prh_token="{TOKEN}', 401), (f'"prh_token"={TOKEN}', 401),
                                 (f"xprh_token={TOKEN}", 401), ("prh_token=wrong", 401),
                                 ("prh_token=\u00e9", 401)):
            with self.subTest(header=header):
                self.assertEqual(self.get("/", auth=False, headers={"Cookie": header})[0], expected)

    def test_cookie_in_a_later_header_field(self):
        for values, expected in ((("other=1", f"prh_token={TOKEN}"), 200),
                                 (("prh_token=stale", f"prh_token={TOKEN}"), 200),
                                 (("other=1", "prh_token=wrong"), 401)):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            with self.subTest(values=values), contextlib.closing(conn):
                conn.putrequest("GET", "/")
                for value in values:
                    conn.putheader("Cookie", value)
                conn.endheaders()
                self.assertEqual(conn.getresponse().status, expected)

    def test_parser_errors_never_echo_the_request(self):
        target = f"/?token={TOKEN}"
        long_line = f"GET {target}".ljust(65537, "a")
        # each sends only what the server reads before refusing, so no reset loses the reply
        for sent, code in ((f"GET {target} x HTTP/1.1\r\n", 400),        # bad syntax
                           (f"GET /plan/alpha?note=a {TOKEN} HTTP/1.1\r\n", 400),  # unescaped space
                           (f"GET /x token={TOKEN} HTTP/1.1\r\n", 400),  # no "?" to strip
                           (f"GET {target} HTTP/{target}\r\n", 400),     # bad version
                           (f"token={TOKEN} /\r\n", 400),                # bad HTTP/0.9 method
                           (f"token={TOKEN} / HTTP/1.1\r\n\r\n", 501),    # unsupported method
                           (f"GET {target} HTTP/2.0\r\n", 505),
                           (long_line, 414)):
            with self.subTest(sent=sent[:60]):
                with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
                    sock.sendall(sent.encode())
                    reply = b"".join(iter(lambda: sock.recv(65536), b"")).decode("latin-1")
                self.assertIn(f"Error code: {code}", reply)
                self.assertNotIn(TOKEN, reply)
                # a framed reply even when the parser failed before reading the version
                self.assertRegex(reply, rf"^HTTP/1\.[01] {code} ")
                self.assertIn("Connection: close\r\n", reply)
                self.assertIn("Referrer-Policy: no-referrer\r\n", reply)
        time.sleep(0.2)  # for anything logged after the last connection closed
        self.assertNotIn(TOKEN, read(self.log))

    def test_headerless_http09_get_still_gets_a_reply(self):
        # Python 3.15 gives such a request a plain dict for headers; the auth gate must cope
        for path, expected in (("/", "401 Unauthorised"), ("/healthz", '{"status":"ok"}')):
            with self.subTest(path=path):
                with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
                    sock.sendall(f"GET {path}\r\n\r\n".encode())  # 3.9 still reads a header block
                    reply = b"".join(iter(lambda: sock.recv(65536), b"")).decode("utf-8")
                self.assertIn(expected, reply)

    def test_cookie_is_secure_behind_https(self):
        base = f"prh_token={TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=7776000"
        for proto, expected in (("https", base + "; Secure"), ("HTTPS, http", base + "; Secure"),
                                ("http", base), ("http, https", base)):
            with self.subTest(proto=proto):
                headers = self.get(f"/?token={TOKEN}", auth=False,
                                   headers={"X-Forwarded-Proto": proto})[1]
                self.assertEqual(headers["Set-Cookie"], expected)

    def test_healthz(self):
        for path, headers in (("/healthz", {}), ("/healthz/", {}), ("/healthz?token=wrong", {}),
                              ("/healthz", self.cookie_header("wrong"))):
            with self.subTest(path=path, headers=headers):
                status, got, body = self.get(path, auth=False, headers=dict(headers))
                self.assertEqual((status, body), (200, '{"status":"ok"}'))
                self.assertNotIn("Set-Cookie", got)
        details = self.get_json("/healthz")
        self.assertEqual(sorted(details), ["plans", "status", "uptime", "version"])
        self.assertEqual((details["status"], details["plans"]), ("ok", 1))
        self.assertIsInstance(details["uptime"], int)
        self.assertRegex(details["version"], r"^\d+\.\d+")

    def test_referrer_policy_on_every_response(self):
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        cases = [("GET", path, True, 200) for path in (
            "/", "/plan/alpha", "/hub/team", "/hub/team/plan/leaf", "/docs/notes", "/feedback",
            "/audits", "/anno-feedback?page=alpha", "/anno-removed?page=alpha", "/healthz",
            "/assets/hub.css", "/assets/hub.js", "/hub-assets/diagram.svg",
            "/mock/alpha/-/mockups/a.html")]
        cases += [("GET", path, True, 404) for path in (
            "/nope", "/plan/nope", "/assets/nope", "/hub-assets/nope", "/mock/alpha/-/nope.html")]
        cases += [("GET", "/healthz", False, 200), ("GET", "/", False, 401),
                  ("POST", "/submit", False, 401), ("POST", "/submit", True, 400),
                  ("POST", "/nope", True, 404), ("POST", "/anno-removed-undo", True, 400),
                  ("GET", "/plan/team", True, 302), ("GET", f"/?token={TOKEN}", False, 302),
                  ("PUT", "/", True, 501)]
        for method, path, auth, expected in cases:
            with self.subTest(method=method, path=path, auth=auth):
                status, headers, _ = self.request(method, path, "" if method == "POST" else None,
                                                  dict(form), auth=auth)
                self.assertEqual((status, headers.get("Referrer-Policy")), (expected, "no-referrer"))
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
            sock.sendall(b"GET /a b HTTP/1.1\r\n\r\n")  # refused before any route
            reply = b"".join(iter(lambda: sock.recv(65536), b""))
        self.assertIn(b"Referrer-Policy: no-referrer", reply)

    def test_the_log_never_holds_the_token(self):
        for path in (f"/plan/alpha?token={TOKEN}", f"/healthz?token={TOKEN}"):
            sock = self.connect(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
            with contextlib.closing(http.client.HTTPResponse(sock, method="GET")) as reply:
                reply.begin()
                reply.read().decode("utf-8")  # raises if the reply is cut short, or not UTF-8
            self.assertEqual(sock.recv(1), b"")  # the server has closed
        time.sleep(0.2)  # for anything logged after that
        log = read(self.log)
        self.assertIn('"GET /plan/alpha HTTP/1.1" 302', log)
        self.assertNotIn(TOKEN, log)

    def test_submit(self):
        review = {"planId": "alpha", "verdict": "approve", "decisions": {"d1": "b"},
                  "decisionNotes": {"d1": "B reads better"}}
        status, body = self.submit(review)
        self.assertEqual((status, json.loads(body)),
                         (200, {"ok": True, "planId": "alpha", "rev": serve.review_rev(review)}))
        self.assertEqual(self.get_json("/feedback")["alpha"], review)
        self.assertIn("B reads better</textarea>", self.page("/plan/alpha"))
        self.assertIn("chip chip-approve", self.page("/"))
        self.assertEqual(self.submit({"planId": "team/deep/core", "verdict": "hold"})[0], 200)

    def test_citations_save_with_token_offsets_and_retired_ids(self):
        anchor = {"v": 1, "doc": "md:proposal.md", "rev": "20:0011223344556677", "section": "",
                  "start": 0, "end": 5, "exact": "quote", "prefix": "", "suffix": "", "apart": True}
        cite = {"anchor": anchor, "target": "notes", "label": "Scope", "at": 3}
        review = {"planId": "alpha", "notes": "😀\ud800[Scope](#cite=c1)",
                  "citations": {"c1": cite}, "citationSeq": 1}
        self.assertEqual(self.submit({**review, "citations": {"c1": {**cite, "at": 2}}})[0], 400)
        self.assertEqual(self.submit(review)[0], 200)
        self.assertEqual(self.get_json("/feedback")["alpha"]["citations"], review["citations"])
        self.assertIn("require apart=true", self.get_json("/feedback")["alpha"]["citationRules"])
        self.assertIn('id="cite-state"', self.page("/plan/alpha"))
        self.assertEqual(self.submit({**review, "notes": ""})[0], 200)
        self.assertEqual(self.get_json("/feedback")["alpha"]["citations"], {})
        self.assertNotIn("citationRules", self.get_json("/feedback")["alpha"])
        self.assertEqual(self.submit(review)[0], 400)
        self.assertEqual(self.get_json("/feedback")["alpha"]["citationSeq"], 1)

    def test_submit_mirrors_the_verdict_into_progress(self):
        path = os.path.join(self.state, "progress.json")
        for seeded in (("alpha", "team/leaf"), ("team/leaf", "alpha")):
            fresh, started = seeded
            with self.subTest(not_started=fresh, in_progress=started):
                write(self.state, "progress.json", {fresh: {"state": "not_started"},
                                                    started: {"state": "in_progress"}})
                for key in seeded:
                    self.assertEqual(self.submit({"planId": key, "verdict": "approve"})[0], 200)
                progress = json.loads(read(path))
                self.assertEqual(progress[fresh], {
                    "state": "approve", "verdict": "approve", "label": "Approve",
                    "done": [], "remaining": []})
                self.assertEqual(progress[started], {"state": "in_progress", "verdict": "approve"})

    def test_submit_rejects(self):
        cases = [({"planId": "nope"}, 400), ({}, 400), ({"planId": ".."}, 400),
                 ({"planId": "../alpha"}, 404), ({"planId": "team/../alpha"}, 404),
                 ({"planId": "team/.."}, 400), ({"planId": "Team/leaf"}, 404),
                 ({"planId": "team/Leaf"}, 400), ({"planId": "plan/hidden"}, 404),
                 ({"planId": "team"}, 400),
                 ({"planId": "alpha", "decisionNotes": {"d1": 3}}, 400),
                 ({"planId": "alpha", "decisionNotes": ["d1"]}, 400)]
        for data, expected in cases:
            with self.subTest(data=data):
                status, body = self.submit(data)
                self.assertEqual((status, json.loads(body)["ok"]), (expected, False))
        self.assertEqual(os.listdir(os.path.join(self.state, "feedback")), [])

    def test_add_replays_the_anchor_it_saved_and_accepts_invalid_anchors_as_legacy(self):
        anchor = {"v": 1, "doc": "md:proposal.md", "rev": "20:0011223344556677", "section": "",
                  "start": 0, "end": 5, "exact": "quote", "prefix": "", "suffix": "", "apart": True}
        for kind in ("feedback", "removed"):
            route = "/anno-" + kind
            for n, supplied in enumerate((anchor, {**anchor, "exact": "\ud800uote"}, "", "{")):
                with self.subTest(kind=kind, n=n):
                    cid = ("%024x" % (10 + n))
                    fields = {"page": "alpha", "cid": cid, "id": "r_" + cid, "srckey": "alpha",
                              "text": "quote", "comment": "note",
                              "anchor": json.dumps(supplied) if isinstance(supplied, dict) else supplied}
                    status, saved = self.form(route + "-add", **fields)
                    self.assertEqual(status, 200)
                    self.assertEqual(saved.get("anchor"), anchor if not n else None)
                    # Replay returns the first stored outcome, even with different metadata.
                    status, replay = self.form(route + "-add", **{**fields, "anchor": json.dumps({**anchor, "apart": False})})
                    self.assertEqual((status, replay.get("anchor")), (200, anchor if not n else None))
                    listed = self.get_json(route + "?page=alpha")["items"]
                    self.assertEqual(len(listed), n + 1)
                    self.assertEqual(listed[-1].get("anchor"), anchor if not n else None)

    def test_annotation_endpoints(self):
        for page in ("alpha", "team/leaf"):
            with self.subTest(page=page):
                query = "?page=" + urllib.parse.quote(page, safe="")
                self.assertEqual(self.form("/anno-feedback-add", page=page)[0], 400)
                status, added = self.form("/anno-feedback-add", page=page, srckey=page,
                                          text="quote", comment="note", gstart="1", gend="6")
                self.assertEqual((status, added["ok"]), (200, True))
                self.assertEqual(self.form("/anno-feedback-edit", page=page, id=added["id"], text="new")[1],
                                 {"ok": True, "edited": 1})
                item, = self.get_json("/anno-feedback" + query)["items"]
                self.assertEqual((item["text"], item["selection"], item["gstart"], item["gend"]),
                                 ("new", "quote", 1, 6))
                self.assertEqual(self.form("/anno-feedback-remove", page=page, id=added["id"])[1],
                                 {"ok": True, "removed": 1})
                self.assertEqual(self.get_json("/anno-feedback" + query), {"items": []})

                self.assertEqual(self.form("/anno-removed-add", page=page, id="c1")[0], 400)
                self.assertEqual(self.form("/anno-removed-add", page=page, id="c1", srckey=page,
                                           text="cut me")[0], 200)
                self.assertEqual(self.form("/anno-removed-edit", page=page, id="c1", reason="dup")[1],
                                 {"ok": True})
                item, = self.get_json("/anno-removed" + query)["items"]
                self.assertEqual((item["text"], item["reason"]), ("cut me", "dup"))
                self.assertEqual(self.form("/anno-removed-undo", page=page, id="c1")[1], {"ok": True})
                self.assertEqual(self.get_json("/anno-removed" + query), {"items": []})
                for path in ("/anno-feedback-remove", "/anno-feedback-edit",
                             "/anno-removed-undo", "/anno-removed-edit"):
                    self.assertEqual(self.form(path, page=page)[0], 400, path)

    def test_bare_page_cannot_change_a_nested_plans_legacy_records(self):
        # a_b_c.jsonl is both the bare plan a_b_c's log and the old flattened a/b/c one
        notes = write(self.state, "annotations/a_b_c.jsonl", jsonl(
            {"id": "n", "srckey": "a/b/c", "text": "nested"},
            {"ts": "t", "srckey": "a/b/c", "text": "nested, no id"},
            "not json",
            {"id": "mine", "srckey": "a_b_c", "text": "bare"},
            {"id": "unowned", "text": "bare too"}))
        cuts = write(self.state, "annotations-removed/a_b_c.jsonl", jsonl(
            {"op": "add", "id": "nested-cut", "srckey": "a/b/c", "text": "cut", "reason": "keep"},
            {"op": "add", "id": "bare-cut", "srckey": "a_b_c", "text": "cut"}))
        before_notes, before_cuts = read(notes), read(cuts)
        digest = "f_" + hashlib.sha1(b"t||nested, no id||a/b/c").hexdigest()[:12]
        for rid in ("n", digest):
            self.assertEqual(self.form("/anno-feedback-edit", page="a_b_c", id=rid, text="x")[1],
                             {"ok": False, "edited": 0, "error": GONE})
            self.assertEqual(self.form("/anno-feedback-remove", page="a_b_c", id=rid)[1],
                             {"ok": False, "removed": 0, "error": GONE})
        self.assertEqual(self.form("/anno-removed-edit", page="a_b_c", id="nested-cut", reason="x")[1],
                         {"ok": False, "error": GONE})
        self.assertEqual(self.form("/anno-removed-undo", page="a_b_c", id="nested-cut")[1], {"ok": False, "error": GONE})
        self.assertEqual((read(notes), read(cuts)), (before_notes, before_cuts))

        # its own and unowned records still change, and the other lines stay as they were
        self.assertEqual(self.form("/anno-feedback-remove", page="a_b_c", id="mine")[1]["removed"], 1)
        self.assertEqual(self.form("/anno-feedback-edit", page="a_b_c", id="unowned", text="x")[1]["edited"], 1)
        self.assertEqual(read(notes).splitlines()[:3], before_notes.splitlines()[:3])
        self.assertEqual(self.form("/anno-removed-undo", page="a_b_c", id="bare-cut")[1], {"ok": True})
        item, = self.get_json("/anno-removed?page=a%2Fb%2Fc")["items"]
        self.assertEqual((item["id"], item["reason"]), ("nested-cut", "keep"))

    def test_nested_routes(self):
        index = self.page("/")
        self.assertIn("href='/hub/team'", index)
        self.assertNotIn("/hub/plan'", index)
        level = self.page("/hub/team")
        self.assertIn("href='/hub/team/plan/leaf'", level)
        self.assertIn("href='/hub/team/deep'", level)
        self.assertIn("Leaf plan", self.page("/hub/team/plan/leaf"))
        self.assertIn("Core plan", self.page("/hub/team/deep/plan/core"))
        for path, location in (("/plan/team", "/hub/team"), ("/hub/team/plan/deep", "/hub/team/deep")):
            status, headers, _ = self.get(path)
            self.assertEqual((status, headers.get("Location")), (302, location))
        self.assert_404("/hub/plan", "/hub/plan/plan/hidden", "/plan/plan", "/hub/Team",
                        "/hub/team/plan/Leaf", "/hub/team/..", "/hub/alpha", "/plan/leaf", "/plan/Alpha")

    def test_sub_hub_with_a_custom_id_is_routed_by_folder_name(self):
        plans = os.path.join(self.root, "plans")
        write(plans, "named/plan.json", {"id": "custom-id", "title": "Named hub"})
        write(plans, "named/plans/kid/plan.json", {"title": "Kid plan"})
        for path in ("/", "/plan/alpha"):
            page = self.page(path)
            self.assertIn("href='/hub/named'", page)
            self.assertNotIn("/hub/custom-id", page)
        self.assertIn("Kid plan", self.page("/hub/named/plan/kid"))
        self.assertEqual(self.submit({"planId": "named/kid", "verdict": "approve"})[0], 200)
        self.assertEqual(self.get_json("/feedback")["named/kid"]["verdict"], "approve")
        status, headers, _ = self.get("/plan/named")
        self.assertEqual((status, headers.get("Location")), (302, "/hub/named"))

    def test_sub_hub_never_shadows_a_leaf_whose_id_is_its_folder_name(self):
        plans = os.path.join(self.root, "plans")
        # each leaf sorts before its sub-hub; one sub-hub has plan.json with another id
        for hub, meta in (("squad", None), ("unit", {"id": "other"})):
            write(plans, f"a-{hub}/plan.json", {"id": hub, "title": f"Leaf {hub}", "mockups": ["m.html"]})
            write(plans, f"a-{hub}/m.html", "<p>m</p>")
            write(plans, f"{hub}/plans/kid/plan.json", {"title": "Kid plan"})
            if meta:
                write(plans, f"{hub}/plan.json", meta)
            # and the same one level down
            write(plans, f"team/plans/a-{hub}/plan.json", {"id": hub, "title": f"Inner {hub}"})
            write(plans, f"team/plans/{hub}/plans/kid/plan.json", {})
        for hub in ("squad", "unit"):
            with self.subTest(hub=hub):
                self.assertIn(f"Leaf {hub}", self.page(f"/plan/{hub}"))
                self.assertIn(f"Inner {hub}", self.page(f"/hub/team/plan/{hub}"))
                self.assertEqual(self.get(f"/mock/{hub}/-/m.html")[0], 200)
                self.assertEqual(self.submit({"planId": hub, "verdict": "approve"})[0], 200)
                self.assertEqual(self.submit({"planId": f"team/{hub}", "verdict": "hold"})[0], 200)
                self.assertIn("Kid plan", self.page(f"/hub/{hub}"))
                data = self.get_json("/feedback")
                self.assertEqual((data[hub]["verdict"], data[f"team/{hub}"]["verdict"]), ("approve", "hold"))
                self.assertIn(f"{hub}/kid", data)
                self.assertIn(f"team/{hub}/kid", data)
        nav = self.page("/plan/squad")
        self.assertEqual(len(re.findall(r"<a class=' active'", nav)), 1)

    def test_feedback_export(self):
        self.submit({"planId": "team/leaf", "verdict": "approve"})
        data = self.get_json("/feedback")
        self.assertEqual(sorted(data), ["alpha", "team/deep/core", "team/leaf"])
        self.assertIsNone(data["alpha"])
        self.assertEqual(data["team/leaf"]["verdict"], "approve")

    def test_mockups(self):
        for path in ("/mock/alpha/-/mockups/a.html", "/mock/team/leaf/-/leaf.html"):
            status, headers, _ = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Security-Policy"].startswith("sandbox allow-scripts;"))
            self.assertNotIn("allow-same-origin", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        frames = re.findall(r"<iframe\b[^>]*>", self.page("/plan/alpha"))
        self.assertEqual(len(frames), 3)
        for frame in frames:
            self.assertEqual(re.findall(r"\bsandbox\b(?:='([^']*)')?", html.unescape(frame)),
                             ["allow-scripts"], frame)
        self.assert_404(
            "/mock/alpha/-/../plan.json", "/mock/alpha/-/mockups/../proposal.md",
            "/mock/alpha/-/%2e%2e/team/plans/leaf/leaf.html", "/mock/alpha/-/%2Fetc%2Fhosts",
            "/mock/alpha/-/mockups/notes.txt", "/mock/alpha/-/proposal.md", "/mock/alpha/mockups/a.html",
            "/mock/../-/plans/alpha/mockups/a.html", "/mock/Alpha/-/mockups/a.html",
            "/mock/Team/leaf/-/leaf.html", "/mock/team/Leaf/-/leaf.html", "/mock/team/-/plan.json")

    def test_hub_assets(self):
        status, headers, body = self.get("/hub-assets/diagram.svg")
        self.assertEqual((status, body, headers["Content-Type"]), (200, SVG, "image/svg+xml"))
        self.assertTrue(headers["Content-Security-Policy"].startswith("sandbox;"))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cache-Control"], "private, no-cache")  # behind the token
        self.assert_404(
            "/hub-assets/page.html", "/hub-assets/missing.svg", "/hub-assets/escape.svg",
            "/hub-assets/../outside/secret.svg", "/hub-assets/%2e%2e/outside/secret.svg",
            "/hub-assets/..%2Foutside%2Fsecret.svg")

    def test_assets(self):
        for name, ctype in (("hub.css", "text/css; charset=utf-8"), ("hub.js", "text/javascript; charset=utf-8"),
                            ("sync.js", "text/javascript; charset=utf-8")):
            status, headers, _ = self.get(f"/assets/{name}?v=1")
            self.assertEqual((status, headers["Content-Type"]), (200, ctype), name)
        plan = self.page("/plan/alpha")
        linked = re.findall(r'(?:href|src)="(/assets/hub\.[a-z]+\?v=[0-9a-f]{8})"', plan)
        self.assertEqual(len(linked), 2)
        # until hub.js attaches its handler, a native submit must not put feedback in a URL
        self.assertIn("<form id='fbform' method='post'>", plan)
        self.assertIn("<button class='btn' type='submit' disabled>", plan)
        self.assert_404("/assets/....//SKILL.md", "/assets/themes/....//....//SKILL.md",
                        "/assets/..././scripts/serve.py", "/assets/themes\\default.css",
                        "/assets/C:/x.css")
        # a raw NUL in the path still gets a 404, not a dropped connection
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        with contextlib.closing(conn):
            conn.connect()
            conn.sock.sendall(b"GET /assets/hub.css\x00x HTTP/1.1\r\nHost: x\r\n"
                              b"Cookie: prh_token=" + TOKEN.encode() + b"\r\n\r\n")
            self.assertRegex(conn.sock.makefile("rb").readline(), rb"^HTTP/1\.[01] 404 ")

    def test_styleguide_shows_every_component_in_both_themes(self):
        self.assertEqual(self.get("/_styleguide", auth=False)[0], 401)
        shell = self.page("/_styleguide")
        page = shell[shell.index("<div class='sg'>"):shell.index("</main>")]
        for theme in ("light", "dark"):
            self.assertEqual(page.count(f"data-theme='{theme}'"), 1)
        for component in ("btn btn-secondary", "btn btn-outline", "btn btn-ghost", "btn btn-destructive",
                          "btn-icon", "badge badge-success", "class='card'", "class='input'", "<textarea",
                          "class='opt'", "class='seg'", "class='tabs'", "sheet-head", "class='popover'",
                          "popover toast", "<kbd>", "class='tooltip'", "alert alert-warning",
                          "class='breadcrumb'", "class='skeleton'", "class='sep'", "<progress"):
            with self.subTest(component=component):
                self.assertEqual(page.count(component) % 2, 0)
                self.assertIn(component, page)
        icons = re.findall(r"<symbol id='i-([a-z]+)'", shell)
        self.assertGreaterEqual(len(icons), 15)
        self.assertEqual(set(re.findall(r"href='#i-([a-z]+)'", page)), set(icons))

    def test_plan_page_has_three_zones(self):
        page = self.page("/plan/alpha")
        for landmark in ('<a class="skip" href="#main">', '<header class="topbar">',
                         "<nav class='outline sheet' id='outline' aria-label='Plan outline'",
                         "<main id='main' class='centre'>",
                         "<aside class='panel sheet' id='review' aria-label='Review'",
                         '<nav class="tabbar" aria-label="Plan sections">'):
            with self.subTest(landmark=landmark):
                self.assertEqual(page.count(landmark), 1)
        self.assertEqual(page.count("<main"), 1)
        # the small-screen menu and bottom bar open the three sheets
        for sheet in ("outline", "review", "cut-tray"):
            self.assertRegex(page, r"<button[^>]* data-sheet=['\"]%s['\"]" % sheet)
            self.assertRegex(page, r"<(nav|aside) [^>]*\bid=['\"]%s['\"]" % sheet)
        # the outline: a document with its read tick, and a link to each heading
        self.assertIn("<input type='checkbox' value='proposal.md' data-doc='doc-0' aria-label='Proposal read'>", page)
        self.assertIn("<details class='spec-section card' id='doc-0' open>", page)
        self.assertIn("<li><a href='#proposal--proposal'>Proposal</a></li>", page)
        self.assertIn("<h3 class='md-h' id='proposal--proposal' tabindex='-1'>Proposal</h3>", page)
        self.assertEqual(page.count("0 of 1 docs read"), 2)
        # the verdict and each decision stay real radio inputs, inside the form
        form = page[page.index("<form id='fbform'"):page.index("</form>")]
        self.assertEqual(len(re.findall(r"<label class='opt[^']*'><input type='radio' name='verdict' ", form)), 4)
        self.assertEqual(len(re.findall(r"<label class='opt[^']*'><input type='radio' name='dec__d1' ", form)), 2)
        self.assertIn("<div id='receipt' class='receipt' role='status'>", form)
        # a decision with mockups says in words where they are, in the document
        # column: no link, so no id that headline HTML or a fragment could match
        self.assertIn("<div class='help-text'></div><div class='help-text'>Its mockups are near the top of the plan."
                      "</div><label class='opt'>", form)
        self.assertIn("<div class='card'><h2>Which layout?</h2><div class='mock-grid'>",
                      page[:page.index("<form id='fbform'")])
        self.assertNotIn("prev-", page)
        # hub.js closes the sheet a link is in, focuses and scrolls to its target, then, once a
        # link to a document is followed, focuses its summary (the browser smoke checks it runs)
        script = read(os.path.join(ASSETS, "hub.js"))
        self.assertIn("closest('.sheet a[href^=\"#\"]')", script)
        self.assertRegex(script, r"opener = sheet\(''\); to\.focus\(\); to\.scrollIntoView\(\);\n.*\n"
                                 r"\s+if \(to == d\) setTimeout\(.*d\.firstChild\.focus\(\); \}\);\n")
        self.assertIn(".md-h,.card{scroll-margin-top:calc(var(--top) + 12px)}", read(os.path.join(ASSETS, "hub.css")))

    def test_the_notes_button_is_named_by_its_label_and_count(self):
        for path in ("/docs/notes", "/plan/alpha"):
            with self.subTest(path=path):
                page = self.page(path)
                # the name comes from both spans, so it survives a small screen hiding the label
                self.assertIn("<button class='btn btn-ghost btn-sm notes' type='button' data-sheet='cut-tray' "
                              "aria-pressed='false' aria-labelledby='notes-label notes-total'>", page)
                self.assertIn("</svg><span id='notes-label'>Notes</span> "
                              "<span class='anno-total' id='notes-total'>0</span></button>", page)
                for unique in ("id='notes-label'", "id='notes-total'"):
                    self.assertEqual(page.count(unique), 1)
        for path in ("/", "/_styleguide"):  # no notes on these pages
            self.assertNotIn("notes-label", self.page(path))

    def test_decision_count_and_the_next_plan_to_review(self):
        page = self.page("/plan/alpha")
        self.assertIn("<p class='xs muted' id='dec-count'>0 of 1 decisions answered</p>"
                      "<progress id='dec-bar' max='1' value='0' aria-label='Decisions answered'></progress>", page)
        self.assertIn("<p class='xs muted' id='dec-warn' hidden></p>", page)
        # the only plan at this level: nothing else is waiting. The link says no more
        # than that; hub.js makes the claim once this plan's own verdict is saved
        done = "All plans reviewed: back to the hub"
        self.assertIn(f"<a class='btn btn-outline' id='next-plan' href='/' data-done='{done}' hidden>Back to the hub</a>", page)
        self.assertEqual(page.count(done), 1)
        self.assertIn("if (v.verdict && next.dataset.done) next.textContent = next.dataset.done;",
                      read(os.path.join(ASSETS, "hub.js")))
        self.assertNotIn("dec-count", self.page("/hub/team/plan/leaf"))  # a plan with no decisions

        write(self.root, "plans/beta/plan.json", {"title": "Beta plan", "decisions": [
            {"id": "d1", "q": "Now?", "default": "y", "options": [{"v": "y", "label": "Yes"}, {"v": "n", "label": "No"}]}]})
        write(self.root, "plans/gamma/plan.json", {"title": "Gamma plan"})
        nxt = lambda path: re.search(r"id='next-plan' href='([^']*)'(?: data-done='([^']*)')? hidden>([^<]*)",
                                     self.page(path)).groups()
        self.assertEqual(nxt("/plan/alpha"), ("/plan/beta", None, "Next plan to review "))
        self.assertEqual(nxt("/plan/gamma"), ("/plan/alpha", None, "Next plan to review "))  # wraps round
        self.assertIn("1 of 1 decisions answered", self.page("/plan/beta"))  # a default is an answer
        self.submit({"planId": "beta", "verdict": "hold"})
        self.assertEqual(nxt("/plan/alpha")[0], "/plan/gamma")
        self.submit({"planId": "gamma", "verdict": "approve"})
        self.assertEqual(nxt("/plan/alpha"), ("/", done, "Back to the hub"))
        self.assertEqual(nxt("/plan/beta")[0], "/plan/alpha")
        # notes with no verdict leave this plan unreviewed, and the page still claims nothing
        self.assertEqual(self.submit({"planId": "alpha", "notes": "only notes"})[0], 200)
        self.assertIn("<span>2 of 3 reviewed</span>", self.page("/"))
        self.assertEqual(nxt("/plan/alpha"), ("/", done, "Back to the hub"))
        self.assertEqual(nxt("/plan/beta")[0], "/plan/alpha")
        self.submit({"planId": "alpha", "verdict": "approve", "decisions": {"d1": "b"}})
        self.assertIn("1 of 1 decisions answered", self.page("/plan/alpha"))
        # within a sub-hub the next plan and the way back stay at that level
        self.assertEqual(nxt("/hub/team/plan/leaf"), ("/hub/team", done, "Back to the hub"))

    def test_shortcut_list_is_on_every_page(self):
        for path in ("/", "/plan/alpha", "/docs/notes", "/_styleguide"):
            with self.subTest(path=path):
                page = self.page(path)
                dialog = page[page.index("<dialog id='keys'"):page.index("</dialog>")]
                self.assertEqual(page.count("<dialog"), 1)
                self.assertEqual(re.findall(r"<kbd>([^<]+)</kbd>", dialog),
                                 ["j", "k", "[", "]", "r", "Ctrl or ⌘", "Enter", "Esc", "?"])
                self.assertIn("<form method='dialog'><button class='btn btn-outline'>Close</button></form>", dialog)
                self.assertIn("<button class='btn btn-ghost btn-icon keys-open' type='button' aria-label='Keyboard shortcuts'", page)
                self.assertIn("Single keys do nothing while a field has the focus.", dialog)
        # every kind of field, a radio or a checkbox included, keeps its single keys
        script = read(os.path.join(ASSETS, "hub.js"))
        self.assertIn("t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;", script)
        self.assertNotIn("radio|checkbox", script)

    def test_heading_ids_leave_the_annotated_text_alone(self):
        write(self.root, "plans/alpha/proposal.md", "# One *two*\n\ntext\n\n## Three\n\n### Four\n")
        page = self.page("/plan/alpha")
        self.assertIn("<h3 class='md-h' id='proposal--one-two' tabindex='-1'>One <em>two</em></h3>", page)
        self.assertIn("<li><a href='#proposal--one-two'>One two</a></li><li><a href='#proposal--three'>Three</a></li></ul>", page)
        self.assertIn("<h5 class='md-h' id='proposal--four'>Four</h5>", page)  # every heading has an id
        self.assertNotIn("href='#proposal--four'", page)  # the outline stops at the second level

    def test_index_filters_progress_and_note_counts(self):
        page = self.page("/")
        self.assertIn("<progress max='1' value='0' aria-label='Plans reviewed'></progress><span>0 of 1 reviewed</span>", page)
        self.assertIn("data-f='' aria-pressed='true'>All <b>1</b>", page)
        self.assertEqual(re.findall(r"data-f='(\w+)' aria-pressed='false'>([\w ]+) <b>(\d)</b>", page),
                         [("needs", "Needs review", "1"), ("approved", "Approved", "0"), ("hold", "Hold", "0"),
                          ("progress", "In progress", "0"), ("done", "Done", "0")])
        self.assertIn("<input class='input search' type='search'", page)
        self.assertIn("href='/plan/alpha' data-s='needs'>", page)
        self.assertIn("href='/hub/team' data-s=''>", page)  # a sub-hub is in no status
        self.assertIn("<span>No notes</span>", page)

        self.submit({"planId": "alpha", "verdict": "reject"})
        self.form("/anno-feedback-add", page="alpha", srckey="alpha", text="quote", comment="note", gstart="1", gend="6")
        self.form("/anno-removed-add", page="alpha", id="r_1", srckey="alpha", text="cut", gstart="1", gend="4")
        page = self.page("/")
        self.assertIn("value='1' aria-label='Plans reviewed'></progress><span>1 of 1 reviewed</span>", page)
        self.assertIn("data-f='rejected' aria-pressed='false'>Rejected <b>1</b>", page)
        self.assertIn("href='/plan/alpha' data-s='rejected'>", page)
        self.assertIn("<span>2 notes</span>", page)
        # a sub-hub level has its own list and controls
        level = self.page("/hub/team")
        self.assertIn("<span>0 of 1 reviewed</span>", level)
        self.assertIn("href='/hub/team/plan/leaf' data-s='needs'>", level)

    def test_every_page_has_the_shell_landmarks(self):
        write(self.root, "state/audits/sweep.json", {"id": "sweep", "title": "Sweep", "findings": []})
        for path in ("/", "/hub/team", "/plan/alpha", "/docs/notes", "/audit/sweep", "/_styleguide"):
            with self.subTest(path=path):
                page = self.page(path)
                self.assertEqual(page.count("<main id='main'"), 1)
                self.assertEqual(page.count('<a class="skip" href="#main">'), 1)
                self.assertEqual(page.count('<header class="topbar">'), 1)
                self.assertIn("aria-label='Theme'", page)
                self.assertNotIn("style='color", page)
        status, _, missing = self.get("/plan/nope")
        self.assertEqual(status, 404)
        self.assertIn("<main id='main' class='page'>", missing)

    def test_research_docs(self):
        self.assertIn("href='/docs/notes'", self.page("/"))
        doc = self.page("/docs/notes")
        self.assertIn("Research notes", doc)
        self.assertIn("<li>finding one</li>", doc)
        self.assert_404("/docs/missing", "/docs/../research/notes")

    # ── connections ──

    def test_stalled_connections_block_nobody(self):
        self.connect()                                             # says nothing
        self.connect(b"GET / HTTP/1.1\r\nHost: x\r\n")             # half the headers
        self.connect(b"POST /submit HTTP/1.1\r\nHost: x\r\n" + self.cookie()
                     + b"Content-Length: 500\r\n\r\n{")                # half the body
        for path in ("/healthz", "/", "/plan/alpha"):
            with self.subTest(path=path):
                started = time.perf_counter()
                self.assertEqual(self.get(path)[0], 200)
                self.assertLess(time.perf_counter() - started, 0.1)

    def test_a_burst_of_connections_is_queued_not_reset(self):
        # several tabs and devices at once; Python 3.9's own backlog of 5 reset them
        socks = [self.connect() for _ in range(40)]
        for sock in socks:
            sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n" + self.cookie() + b"\r\n")
        for sock in socks:
            self.assertRegex(sock.makefile("rb").readline(), rb"^HTTP/1\.1 200 ")

    def test_a_connection_is_reused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        with contextlib.closing(conn):
            headers = {"Cookie": f"prh_token={TOKEN}",
                       "Content-Type": "application/x-www-form-urlencoded"}
            sockets = []
            for method, path, body in (("GET", "/plan/alpha", None),
                                       ("POST", "/anno-feedback-add", "page=alpha&comment=hi"),
                                       ("GET", "/plan/team", None),  # a redirect
                                       ("GET", "/healthz", None)):
                conn.request(method, path, body=body, headers=headers)
                sockets.append(conn.sock)
                resp = conn.getresponse()
                self.assertEqual(resp.version, 11)
                resp.read()
            self.assertEqual(len(set(map(id, sockets))), 1)

    def test_an_unread_body_is_never_taken_for_a_request(self):
        body = b"notes=pasted-private-words"
        for line, auth in ((b"POST /submit", b""), (b"POST /nope", self.cookie()),
                           (b"GET /healthz", self.cookie())):
            with self.subTest(line=line):
                sock = self.connect(line + b" HTTP/1.1\r\nHost: x\r\n" + auth
                                    + b"Content-Length: %d\r\n\r\n" % len(body) + body)
                reply = sock.makefile("rb").read()  # ends because the server closes
                self.assertEqual(reply.count(b"HTTP/1.1 "), 1)
                self.assertIn(b"Connection: close", reply)
        self.assertNotIn("pasted-private-words", read(self.log))

    def test_half_a_note_is_not_saved(self):
        sock = self.connect(b"POST /anno-feedback-add HTTP/1.1\r\nHost: x\r\n" + self.cookie()
                            + b"Content-Length: 900\r\n\r\npage=alpha&comment=cut+off")
        sock.shutdown(socket.SHUT_WR)
        self.assertRegex(sock.makefile("rb").readline(), rb"^HTTP/1\.1 408 ")
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})

    # ── bytes ──

    def test_gzip(self):
        with open(os.path.join(self.root, "assets", "dot.png"), "wb") as fh:
            fh.write(b"\x89PNG" + bytes(400))
        for path in ("/", "/plan/alpha", "/feedback", "/healthz", "/assets/hub.js",
                     "/mock/alpha/-/mockups/a.html", "/hub-assets/diagram.svg", "/plan/missing"):
            with self.subTest(path=path):
                status, headers, plain = self.fetch(path)
                self.assertNotIn("Content-Encoding", headers)
                self.assertEqual(headers["Vary"], "Accept-Encoding")
                packed = self.fetch(path, {"Accept-Encoding": "br, gzip;q=0.8"})
                self.assertEqual((packed[0], packed[1]["Content-Encoding"], packed[1]["Vary"]),
                                 (status, "gzip", "Accept-Encoding"))
                self.assertEqual(int(packed[1]["Content-Length"]), len(packed[2]))
                self.assertEqual(gzip.decompress(packed[2]), plain)
        for path, accept in (("/plan/alpha", "gzip;q=0"), ("/hub-assets/dot.png", "gzip")):
            self.assertNotIn("Content-Encoding", self.fetch(path, {"Accept-Encoding": accept})[1], path)

    def test_a_body_over_a_mebibyte_is_packed_fast_and_not_kept(self):
        handler = sys.modules["prh.handler"]
        rng = random.Random(56)
        small = "".join(rng.choices("&><", k=1 << 20)).encode()
        big = small + b"&"
        handler._gzipped_page.cache_clear()
        with mock.patch.object(handler.gzip, "compress", wraps=gzip.compress) as packed:
            for body in (small, small, big, big):
                self.assertEqual(gzip.decompress(handler._gzipped(body)), body)
        # the page of 1 MiB at level 6, once (it is kept); the larger body at level 1, each time
        self.assertEqual(packed.call_args_list, [mock.call(small, 6), mock.call(big, 1), mock.call(big, 1)])
        self.assertEqual(handler._gzipped_page.cache_info().currsize, 1)
        handler._gzipped_page.cache_clear()

    def test_a_gzipped_page_follows_an_edit_that_keeps_its_size(self):
        # gzip output is cached by the page it compresses
        doc = os.path.join(self.root, "plans/alpha/proposal.md")
        for word in ("Alpha body.", "Bravo body."):
            with open(doc, "r+", encoding="utf-8") as fh:
                fh.write("# Proposal\n\n%s\n" % word)
            status, headers, body = self.fetch("/plan/alpha", {"Accept-Encoding": "gzip"})
            self.assertEqual((status, headers["Content-Encoding"]), (200, "gzip"))
            self.assertIn(word.encode(), gzip.decompress(body))

    def test_pages_revalidate_with_an_etag(self):
        status, headers, _ = self.fetch("/plan/alpha")
        tag = headers["ETag"]
        self.assertEqual((status, headers["Cache-Control"]), (200, "private, no-cache"))
        for accept in ("identity", "gzip"):
            status, headers, body = self.fetch("/plan/alpha", {"If-None-Match": tag, "Accept-Encoding": accept})
            self.assertEqual((status, body, headers["ETag"], headers["Vary"]),
                             (304, b"", tag, "Accept-Encoding"))
        # never without auth, not even for the right tag
        status, headers, _ = self.fetch("/plan/alpha", {"If-None-Match": tag}, auth=False)
        self.assertEqual(status, 401)
        self.assertNotIn("ETag", headers)
        write(self.root, "plans/alpha/proposal.md", "# Proposal\n\nRewritten body.\n")
        status, headers, body = self.fetch("/plan/alpha", {"If-None-Match": tag})
        self.assertEqual(status, 200)
        self.assertNotEqual(headers["ETag"], tag)
        self.assertIn(b"Rewritten body.", body)
        for path in ("/", "/hub/team", "/hub/team/plan/leaf", "/docs/notes"):
            tag = self.fetch(path)[1]["ETag"]
            self.assertEqual(self.fetch(path, {"If-None-Match": tag})[0], 304, path)
        # live data is never stored
        for path in ("/feedback", "/anno-feedback?page=alpha", "/healthz"):
            headers = self.fetch(path)[1]
            self.assertEqual((headers["Cache-Control"], "ETag" in headers), ("no-store", False), path)

    def test_assets_are_immutable_only_under_their_own_hash(self):
        urls = re.findall(r'(?:href|src)="(/assets/[a-z-]+\.[a-z]+\?v=[0-9a-f]{8})"', self.page("/plan/alpha"))
        self.assertEqual([u.split("?")[0] for u in urls],
                         ["/assets/hub.css", "/assets/cite.css", "/assets/hub.js", "/assets/anchors.js",
                          "/assets/cite-editor.js", "/assets/cite-chips.js", "/assets/anno-anchors.js", "/assets/cite-link.js", "/assets/sync.js"])
        for url in urls:
            self.assertEqual(self.fetch(url)[1]["Cache-Control"], "private, max-age=31536000, immutable")
        for url in ("/assets/hub.js", "/assets/hub.js?v=00000000", "/assets/themes/default.css"):
            status, headers, _ = self.fetch(url)
            self.assertEqual((status, headers["Cache-Control"]), (200, "private, no-cache"), url)
            self.assertEqual(self.fetch(url, {"If-None-Match": headers["ETag"]})[0], 304, url)
        # mockups and hub assets keep their sandbox headers, also on a 304
        mock = self.fetch("/mock/alpha/-/mockups/a.html")[1]
        self.assertEqual((mock["Cache-Control"], mock["Content-Security-Policy"].split()[0]), ("no-store", "sandbox"))
        svg = self.fetch("/hub-assets/diagram.svg")[1]
        status, headers, _ = self.fetch("/hub-assets/diagram.svg", {"If-None-Match": svg["ETag"]})
        self.assertEqual((status, headers["Content-Security-Policy"]), (304, svg["Content-Security-Policy"]))

    # ── live updates ──

    def test_version(self):
        meta = os.path.join(self.root, "plans/alpha/plan.json")
        plan = json.loads(read(meta))
        plan["mockups"].append("mockups/c.html")
        write(os.path.dirname(meta), "plan.json", plan)
        self.assertEqual(self.get("/version?plan=alpha", auth=False)[0], 401)
        version = self.get_json("/version?plan=alpha")["version"]
        self.assertRegex(version, r"^[0-9a-f]{12}$")
        self.assertIn(f"id='plan-version' value='{version}'", self.page("/plan/alpha"))
        write(self.root, "plans/alpha/.DS_Store", "noise")
        self.assertEqual(self.get_json("/version?plan=alpha")["version"], version)
        leaf = self.get_json("/version?plan=team%2Fleaf")["version"]
        write(self.root, "plans/alpha/mockups/c.html", "<p>new</p>")
        self.assertNotEqual(self.get_json("/version?plan=alpha")["version"], version)
        self.assertEqual(self.get_json("/version?plan=team%2Fleaf")["version"], leaf)
        # a4f3562 read each document on every request: a document replaced, or
        # rewritten in place, with its old size and mtime still shows anew
        doc = write(self.root, "plans/alpha/proposal.md", "# Proposal\n\nAlpha text.\n")
        self.assertIn(b"Alpha text.", self.fetch("/plan/alpha")[2])
        for how, word in (("replaced", "Bravo"), ("rewritten in place", "Delta")):
            with self.subTest(how=how):
                tag = self.fetch("/plan/alpha")[1]["ETag"]
                version = self.get_json("/version?plan=alpha")["version"]
                old = os.stat(doc)
                target = os.path.join(os.path.dirname(doc), ".proposal.new") if how == "replaced" else doc
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write("# Proposal\n\n%s text.\n" % word)
                os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
                os.replace(target, doc)
                self.assertEqual((os.stat(doc).st_size, os.stat(doc).st_mtime_ns), (old.st_size, old.st_mtime_ns))
                status, _, body = self.fetch("/plan/alpha", {"If-None-Match": tag})
                self.assertEqual(status, 200)
                self.assertIn(("%s text." % word).encode(), body)
                self.assertNotEqual(self.get_json("/version?plan=alpha")["version"], version)
        self.assert_404("/version", "/version?plan=team", "/version?plan=nope",
                        "/version?plan=..%2Falpha", "/version?plan=plan%2Fhidden")
        self.assertNotIn("/version", read(self.log))

    # ── retried and concurrent saves ──

    def test_a_retried_save_is_applied_once(self):
        cid = "0123456789abcdef01234567"
        add = dict(page="alpha", srckey="alpha", text="quote", comment="first", cid=cid)
        first = self.form("/anno-feedback-add", **add)
        self.assertEqual(first, (200, {"ok": True, "id": "fb_" + cid}))
        self.assertEqual(self.form("/anno-feedback-add", **add), first)
        self.assertEqual(len(self.get_json("/anno-feedback?page=alpha")["items"]), 1)
        # a retried edit does not undo a later one
        edit = dict(page="alpha", id="fb_" + cid, text="second", cid="e1")
        self.form("/anno-feedback-edit", **edit)
        self.form("/anno-feedback-edit", **dict(edit, text="third", cid="e2"))
        self.assertEqual(self.form("/anno-feedback-edit", **edit)[1], {"ok": True, "edited": 1})
        self.assertEqual(self.get_json("/anno-feedback?page=alpha")["items"][0]["text"], "third")
        # a retried removal finds the note gone, which is what it asked for
        for _ in range(2):
            self.assertEqual(self.form("/anno-feedback-remove", page="alpha", id="fb_" + cid, cid="r1")[1]["ok"], True)
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})

        cut = dict(page="alpha", id="r_1", srckey="alpha", text="cut me", cid="c1")
        first = self.form("/anno-removed-add", **cut)
        self.assertEqual(self.form("/anno-removed-add", **cut), first)
        self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")
        self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")
        self.form("/anno-removed-add", **cut)
        self.assertEqual(self.get_json("/anno-removed?page=alpha"), {"items": []})
        with open(os.path.join(self.state, "annotations-removed", "alpha.jsonl")) as fh:
            self.assertEqual(len(fh.readlines()), 2)

    def test_a_save_is_known_by_its_own_record(self):
        # a crash right after a save leaves only the saved record: a retry still applies once
        add = dict(page="alpha", srckey="alpha", text="quote", comment="hi", cid="0123456789abcdef01234567")
        cut = dict(page="alpha", id="r_1", srckey="alpha", text="cut me", cid="c1")
        replies = [self.form("/anno-feedback-add", **add), self.form("/anno-removed-add", **cut)]
        for name in os.listdir(self.state):
            if os.path.isfile(os.path.join(self.state, name)) and not name.startswith("hub-id"):
                os.remove(os.path.join(self.state, name))
        self.assertEqual(self.form("/anno-feedback-add", **add), replies[0])
        self.assertEqual(self.form("/anno-removed-add", **cut), replies[1])
        self.assertEqual(len(self.get_json("/anno-feedback?page=alpha")["items"]), 1)
        self.assertEqual(len(self.get_json("/anno-removed?page=alpha")["items"]), 1)
        self.assertFalse(os.path.exists(os.path.join(self.state, "client-ids.jsonl")))

    def test_a_retried_add_cannot_bring_back_a_deleted_note(self):
        cid = "0123456789abcdef01234567"
        add = dict(page="alpha", srckey="alpha", text="quote", comment="hi", cid=cid)
        first = self.form("/anno-feedback-add", **add)  # saved, but its reply is lost
        self.form("/anno-feedback-edit", page="alpha", id="fb_" + cid, text="edited", cid="e1")
        self.assertEqual(self.form("/anno-feedback-remove", page="alpha", id="fb_" + cid)[1],
                         {"ok": True, "removed": 1})  # another reviewer
        self.assertEqual(self.form("/anno-feedback-add", **add), (200, dict(first[1], deleted=True)))  # the browser retries
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})
        self.assertEqual(self.form("/anno-feedback-edit", page="alpha", id="fb_" + cid, text="x", cid="e1")[1],
                         {"ok": False, "edited": 0, "error": GONE})
        # removing it again is still acknowledged, and a live note keeps its client ids
        self.assertEqual(self.form("/anno-feedback-remove", page="alpha", id="fb_" + cid)[1],
                         {"ok": True, "removed": 0})
        self.form("/anno-feedback-add", **dict(add, cid="1" * 24))
        live = [json.loads(line) for line in read(os.path.join(self.state, "annotations", "alpha.jsonl")).splitlines()]
        self.assertEqual([(n["id"], n["cids"]) for n in live if not n.get("deleted")], [("fb_" + "1" * 24, ["1" * 24])])

    def test_a_retried_add_of_a_deleted_record_says_so(self):
        # the first try was saved but its reply lost; another tab deleted the record
        add = dict(page="alpha", srckey="alpha", text="quote", comment="hi", cid="0123456789abcdef01234567")
        self.assertNotIn("deleted", self.form("/anno-feedback-add", **add)[1])
        self.assertNotIn("deleted", self.form("/anno-feedback-add", **add)[1])  # a retry of a live note
        self.form("/anno-feedback-remove", page="alpha", id="fb_" + add["cid"])
        status, reply = self.form("/anno-feedback-add", **add)
        self.assertEqual((status, reply.get("ok"), reply.get("deleted")), (200, True, True))
        cut = dict(page="alpha", id="r_1", srckey="alpha", text="cut me", cid="c1")
        self.assertNotIn("deleted", self.form("/anno-removed-add", **cut)[1])
        self.assertNotIn("deleted", self.form("/anno-removed-add", **cut)[1])
        self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")
        status, reply = self.form("/anno-removed-add", **cut)
        self.assertEqual((status, reply.get("deleted")), (200, True))
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})
        self.assertEqual(self.get_json("/anno-removed?page=alpha"), {"items": []})

    def test_an_edit_of_a_removed_cut_is_refused(self):
        self.form("/anno-removed-add", page="alpha", id="r_1", srckey="alpha", text="cut me", cid="c1")
        edit = dict(page="alpha", id="r_1", reason="first reason", cid="e1")
        self.assertEqual(self.form("/anno-removed-edit", **edit)[1], {"ok": True})
        self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")  # another tab
        self.assertEqual(self.form("/anno-removed-edit", **dict(edit, cid="e2"))[1], {"ok": False, "error": GONE})
        self.assertEqual(self.form("/anno-removed-edit", **edit)[1], {"ok": True})  # a retry of the saved edit
        self.assertEqual(self.get_json("/anno-removed?page=alpha"), {"items": []})

    def test_304_408_and_409_carry_referrer_policy(self):
        tag = self.fetch("/plan/alpha")[1]["ETag"]
        status, headers, _ = self.fetch("/plan/alpha", {"If-None-Match": tag})
        replies = {"304": (status, headers)}
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        replies["hub 409"] = self.request("POST", "/anno-feedback-add", "page=alpha&comment=x&hub=" + "0" * 16, form)[:2]
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "hold"})[0], 200)
        stale = json.dumps({"planId": "alpha", "verdict": "approve", "rev": serve.review_rev(None)})
        replies["rev 409"] = self.request("POST", "/submit", stale, {"Content-Type": "application/json"})[:2]
        for name, (status, headers) in replies.items():
            with self.subTest(reply=name):
                self.assertEqual((status, headers.get("Referrer-Policy")), (int(name[-3:]), "no-referrer"))
        # a body that ends early
        sock = self.connect(b"POST /anno-feedback-add HTTP/1.1\r\nHost: x\r\n" + self.cookie()
                            + b"Content-Length: 90\r\n\r\npage=alpha")
        sock.shutdown(socket.SHUT_WR)
        reply = sock.makefile("rb").read()
        self.assertRegex(reply, rb"^HTTP/1\.1 408 ")
        self.assertIn(b"\r\nConnection: close\r\n", reply)
        self.assertIn(b"\r\nReferrer-Policy: no-referrer\r\n", reply)

    def test_a_stale_review_is_refused(self):
        def rev(path):
            return re.search(r"name='rev' value='([0-9a-f]{16})'", self.page(path)).group(1)

        def send(key, verdict, base):
            status, body = self.submit({"planId": key, "verdict": verdict, "rev": base})
            return status, json.loads(body)

        base = rev("/plan/alpha")
        status, reply = send("alpha", "approve", base)
        self.assertEqual(status, 200)
        self.assertEqual(rev("/plan/alpha"), reply["rev"])
        # a second tab built on the old one is told which review is stored now
        self.assertEqual(send("alpha", "reject", base), (409, {
            "ok": False, "rev": reply["rev"],
            "error": "a newer review of this plan has been saved since this page loaded"}))
        self.assertEqual(self.get_json("/feedback")["alpha"]["verdict"], "approve")
        # and replaces it only by sending that rev back
        status, replaced = send("alpha", "hold", reply["rev"])
        self.assertEqual(status, 200)
        self.assertEqual(self.get_json("/feedback")["alpha"]["verdict"], "hold")
        self.assertEqual(send("alpha", "reject", reply["rev"])[1]["rev"], replaced["rev"])
        # a nested plan whose review is still in the legacy flattened file
        write(self.state, "feedback/team_leaf.json", {"planId": "team/leaf", "verdict": "hold"})
        legacy = rev("/hub/team/plan/leaf")
        self.assertEqual(legacy, serve.review_rev({"planId": "team/leaf", "verdict": "hold"}))
        self.assertEqual(send("team/leaf", "approve", serve.review_rev(None))[0], 409)
        self.assertEqual(send("team/leaf", "approve", legacy)[0], 200)

    def test_writes_for_another_hub_are_refused(self):
        hub = re.search(r'data-hub="([0-9a-f]{16})"', self.page("/")).group(1)
        self.assertIn(f'data-hub="{hub}"', self.page("/plan/alpha"))
        self.assertEqual(read(os.path.join(self.state, "hub-id")), hub)
        other = "0" * 16
        for path, fields in (("/anno-feedback-add", dict(comment="x")),
                             ("/anno-feedback-edit", dict(id="n", text="x")),
                             ("/anno-feedback-remove", dict(id="n")),
                             ("/anno-removed-add", dict(id="c", text="x")),
                             ("/anno-removed-edit", dict(id="c", reason="x")),
                             ("/anno-removed-undo", dict(id="c"))):
            with self.subTest(path=path):
                status, reply = self.form(path, page="alpha", hub=other, **fields)
                self.assertEqual((status, reply["ok"]), (409, False))
        status, body = self.submit({"planId": "alpha", "verdict": "approve", "hub": other})
        self.assertEqual((status, json.loads(body)),
                         (409, {"ok": False, "error": "this page is from a different hub"}))
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})
        self.assertEqual(self.get_json("/anno-removed?page=alpha"), {"items": []})
        self.assertIsNone(self.get_json("/feedback")["alpha"])
        self.assertEqual(self.form("/anno-feedback-add", page="alpha", comment="x", hub=hub)[0], 200)
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "hold", "hub": hub})[0], 200)

    def test_a_write_with_an_empty_hub_value_is_refused(self):
        # a page sends its hub id with every save: an empty one came from a page with no id
        for path, fields in (("/anno-feedback-add", dict(comment="x")),
                             ("/anno-removed-add", dict(id="c", text="x")),
                             ("/anno-feedback-edit", dict(id="n", text="x")),
                             ("/anno-removed-undo", dict(id="c"))):
            with self.subTest(path=path):
                self.assertEqual(self.form(path, page="alpha", hub="", **fields),
                                 (409, {"ok": False, "error": "this page is from a different hub"}))
        self.assertEqual(self.get_json("/anno-feedback?page=alpha"), {"items": []})
        self.assertEqual(self.get_json("/anno-removed?page=alpha"), {"items": []})
        # a client that names no hub is not a page: SKILL.md's curl smoke test, an agent
        self.assertEqual(self.form("/anno-feedback-add", page="alpha", comment="x")[0], 200)
        self.assertEqual(self.form("/anno-removed-add", page="alpha", id="c", text="x")[0], 200)

    def test_a_review_that_cannot_be_written_is_not_saved(self):
        if os.geteuid() == 0:
            self.skipTest("root can write to a read-only folder")
        feedback = os.path.join(self.state, "feedback")
        os.makedirs(feedback, exist_ok=True)
        os.chmod(feedback, 0o500)  # the review write fails
        self.addCleanup(os.chmod, feedback, 0o700)
        review = {"planId": "team/deep/core", "verdict": "hold", "notes": "marker note"}
        self.assertEqual(self.submit(review), (500, '{"ok": false, "error": "could not save"}'))
        os.chmod(feedback, 0o700)
        self.assertIsNone(self.get_json("/feedback")["team/deep/core"])
        os.makedirs(os.path.join(self.state, "progress.json.tmp"))  # now the progress write fails
        self.assertEqual(self.submit(review)[0], 500)
        self.assertEqual(self.get_json("/feedback")["team/deep/core"], review)  # see Known limits
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "hold"})[0], 500)
        os.rmdir(os.path.join(self.state, "progress.json.tmp"))
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "approve"})[0], 200)
        log = read(self.log)  # the start-up lines name the state folder; nothing else may
        self.assertEqual(log.count("\n  [feedback] could not save\n"), 3)
        for private in ("Traceback", "Error", "feedback/", ".json", "deep", "marker"):
            self.assertNotIn(private, log)

    def test_an_unreadable_review_is_never_replaced(self):
        refused = (500, '{"ok": false, "error": "could not read the saved review"}')
        broken = ['{"planId": "alpha", "verd', "[1, 2]", "null", "7", b"\xff\xfe{}"]
        nested = sys.modules["prh.state"]._state_name("team/leaf")  # its own file, not the legacy one
        for key, name, page in (("alpha", "alpha", "/plan/alpha"),
                                ("team/leaf", nested, "/hub/team/plan/leaf")):
            path = os.path.join(self.state, "feedback", name + ".json")
            for content in broken:
                with self.subTest(key=key, content=content):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as fh:
                        fh.write(content if isinstance(content, bytes) else content.encode())
                    for rev in ({}, {"rev": serve.review_rev(None)}):  # what a blank form sends
                        self.assertEqual(self.submit(dict({"planId": key, "verdict": "approve"}, **rev)), refused)
                    with open(path, "rb") as fh:
                        self.assertEqual(fh.read(), content if isinstance(content, bytes) else content.encode())
                    # the other readers still see no review, as before
                    self.assertIsNone(self.get_json("/feedback")[key])
                    self.assertEqual(self.get("/")[0], 200)
                    self.assertEqual(self.get(page)[0], 200)
            os.remove(path)
        path = os.path.join(self.state, "feedback", "alpha.json")
        refusals = 2 * 2 * len(broken)
        if os.geteuid() != 0:  # root reads a file whatever its mode
            write(self.state, "feedback/alpha.json", {"planId": "alpha", "verdict": "hold"})
            os.chmod(path, 0)
            self.addCleanup(os.chmod, path, 0o600)
            self.assertEqual(self.submit({"planId": "alpha", "verdict": "approve"}), refused)
            refusals += 1
        self.assertFalse(os.path.exists(os.path.join(self.state, "progress.json")))
        log = read(self.log)
        self.assertEqual(log.count("\n  [feedback] could not read the saved review\n"), refusals)
        for private in ("Traceback", "Error", "feedback/", ".json"):
            self.assertNotIn(private, log)

    def test_unreadable_progress_is_never_replaced(self):
        other = {"state": "in_progress", "done": ["marker step"]}
        broken = [json.dumps({"team/leaf": other})[:-9], "[]", "null", "", b"\xff\xfe{}"]
        if hasattr(os, "geteuid") and os.geteuid() != 0:  # root reads a file whatever its mode
            broken.append(None)  # chmod 000
        path = os.path.join(self.state, "progress.json")
        for case, content in enumerate(broken):
            with self.subTest(content=content):
                if content is None:
                    content = json.dumps({"team/leaf": other})
                    write(self.state, "progress.json", content)
                    mode = 0
                else:
                    mode = 0o600
                    os.makedirs(self.state, exist_ok=True)
                content = content if isinstance(content, bytes) else content.encode()
                if mode:
                    with open(path, "wb") as fh:
                        fh.write(content)
                else:
                    os.chmod(path, 0)
                    self.addCleanup(os.chmod, path, 0o600)
                review = {"planId": "alpha", "verdict": "hold", "notes": str(case)}
                self.assertEqual(self.submit(review)[0], 200)
                os.chmod(path, 0o600)
                with open(path, "rb") as fh:
                    self.assertEqual(fh.read(), content)
                if not mode:
                    os.chmod(path, 0)
                self.assertEqual(self.get_json("/feedback")["alpha"], review)
                self.assertIn(">Hold<", self.page("/"))
                self.assertEqual(self.get("/plan/alpha")[0], 200)
                os.chmod(path, 0o600)
        failures = len(broken)
        if os.name != "nt":  # a link to itself: even asking whether the file exists fails
            os.remove(path)
            os.symlink("progress.json", path)
            self.assertEqual(self.submit({"planId": "alpha", "verdict": "hold"})[0], 200)
            self.assertTrue(os.path.islink(path))
            os.remove(path)
            failures += 1
        log = read(self.log)
        self.assertEqual(log.count("\n  [progress] could not read the saved progress; left as it was\n"),
                         failures)  # the whole line: no path or plan name on it
        for private in ("Traceback", "Error", "progress.json", "marker"):
            self.assertNotIn(private, log)
        write(self.state, "progress.json", {"team/leaf": other})  # repaired: mirrored again
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "approve"})[0], 200)
        progress = json.loads(read(path))
        self.assertEqual(progress["team/leaf"], other)
        self.assertEqual(progress["alpha"]["verdict"], "approve")

    def test_an_annotation_that_cannot_be_written_is_not_saved(self):
        if os.geteuid() == 0:
            self.skipTest("root can write to a read-only folder")
        self.assertEqual(self.form("/anno-feedback-add", page="alpha", comment="marker one")[0], 200)
        note = self.get_json("/anno-feedback?page=alpha")["items"][0]["id"]
        self.assertEqual(self.form("/anno-removed-add", page="alpha", id="r_1", srckey="alpha",
                                   text="marker cut")[0], 200)
        for folder in ("annotations", "annotations-removed"):
            folder = os.path.join(self.state, folder)
            for name in os.listdir(folder):
                os.chmod(os.path.join(folder, name), 0o400)
            os.chmod(folder, 0o500)
            self.addCleanup(os.chmod, folder, 0o700)
        before = (self.get_json("/anno-feedback?page=alpha"), self.get_json("/anno-removed?page=alpha"))
        for path, fields in (
                ("/anno-feedback-add", {"comment": "marker two"}),
                ("/anno-feedback-edit", {"id": note, "text": "marker edit"}),
                ("/anno-feedback-remove", {"id": note}),
                ("/anno-removed-add", {"id": "r_2", "srckey": "alpha", "text": "marker cut two"}),
                ("/anno-removed-undo", {"id": "r_1"}),
                ("/anno-removed-edit", {"id": "r_1", "reason": "marker reason"})):
            with self.subTest(path=path):
                self.assertEqual(self.form(path, page="alpha", **fields),
                                 (500, {"ok": False, "error": "could not save"}))
        self.assertEqual((self.get_json("/anno-feedback?page=alpha"), self.get_json("/anno-removed?page=alpha")),
                         before)
        log = read(self.log)  # one line per failure, naming no page, id, text or file
        log = log[log.index("\n\n", log.index("  HUB ")):]  # the start-up lines list the plans
        self.assertEqual(log.count("\n  [annotation] could not save\n"), 6)
        for private in ("Traceback", "Error", "annotations", ".jsonl", "alpha", "marker", "r_1", "r_2"):
            self.assertNotIn(private, log)

    def test_a_log_cut_short_still_saves_the_next_note_and_cut(self):
        note = json.dumps({"id": "fb_old", "srckey": "alpha", "text": "old"})
        cut = json.dumps({"op": "add", "id": "r_old", "srckey": "alpha", "text": "old"})
        write(self.state, "annotations/alpha.jsonl", note + "\n" + note[:15])  # a crash mid-append
        write(self.state, "annotations-removed/alpha.jsonl", cut)  # a full disk took the newline
        cid = "a" * 24
        self.assertEqual(self.form("/anno-feedback-add", page="alpha", srckey="alpha", comment="new", cid=cid),
                         (200, {"ok": True, "id": "fb_" + cid}))
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=alpha")["items"]], ["old", "new"])
        status, reply = self.form("/anno-removed-add", page="alpha", id="r_new", srckey="alpha", text="new", cid="c1")
        self.assertEqual((status, reply.get("deleted")), (200, None))
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=alpha")["items"]], ["r_old", "r_new"])

    def test_a_save_after_a_record_that_is_not_an_object_reads_back_and_shows(self):
        # JSON that is not an object is skipped by every replay alike, so a save's
        # read-back and the page's GET agree: a 200 is always visible on reload
        junk = ["null", "5", "[1]", '"s"', "{"]
        write(self.state, "annotations/alpha.jsonl", "\n".join(junk) + "\n")
        write(self.state, "annotations-removed/alpha.jsonl", "\n".join(junk) + "\n")
        status, reply = self.form("/anno-removed-add", page="alpha", id="r_new", srckey="alpha", text="new", cid="c1")
        self.assertEqual((status, reply.get("deleted")), (200, None))
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=alpha")["items"]], ["r_new"])
        cid = "b" * 24
        self.assertEqual(self.form("/anno-feedback-add", page="alpha", srckey="alpha", comment="new", cid=cid),
                         (200, {"ok": True, "id": "fb_" + cid}))
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=alpha")["items"]], ["new"])
        # an edit or a removal rewrites the log: the lines it cannot read stay as they were
        self.assertEqual(self.form("/anno-feedback-edit", page="alpha", id="fb_" + cid, text="newer")[0], 200)
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=alpha")["items"]], ["newer"])
        self.assertEqual(self.form("/anno-feedback-remove", page="alpha", id="fb_" + cid)[0], 200)
        self.assertEqual(self.get_json("/anno-feedback?page=alpha")["items"], [])
        self.assertEqual(read(os.path.join(self.state, "annotations", "alpha.jsonl")).split("\n")[:len(junk)], junk)

    def test_a_cut_saved_after_ids_no_replay_can_use_reads_back_and_shows(self):
        # an add, undo or edit whose id is a list or an object names no cut to any
        # replay, so the save is confirmed and shown; a legacy number id still shows
        write(self.state, "annotations-removed/alpha.jsonl", jsonl(
            {"op": "add", "id": ["r_new"], "srckey": "alpha", "text": "x"},
            {"op": "add", "id": {"a": 1}, "srckey": "alpha", "text": "x"},
            {"op": "remove", "id": ["r_new"]}, {"op": "edit", "id": {"a": 1}, "reason": "x"},
            {"op": "add", "id": 7, "srckey": "alpha", "text": "legacy"}))
        status, reply = self.form("/anno-removed-add", page="alpha", id="r_new", srckey="alpha", text="new", cid="c1")
        self.assertEqual((status, reply.get("deleted")), (200, None))
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=alpha")["items"]], [7, "r_new"])

    def strict_json(self, body):
        """body parsed as JSON.parse would: NaN and Infinity are not JSON."""
        def refuse(word):
            raise ValueError(word)
        return json.loads(body, parse_constant=refuse)

    def test_a_damaged_log_still_serves_its_records(self):
        note = json.dumps({"id": "n1", "srckey": "alpha", "text": "kept"})
        cut = json.dumps({"op": "add", "id": "r_1", "srckey": "alpha", "text": "kept"})
        for folder, line in (("annotations", note), ("annotations-removed", cut)):
            path = write(self.state, f"{folder}/alpha.jsonl", "")
            with open(path, "wb") as fh:
                fh.write(b"\n".join([BAD_LINE] + [l.encode() for l in DEEP_LINES] + [line.encode()]) + b"\n")
        for route in ("/anno-feedback?page=alpha", "/anno-removed?page=alpha"):
            with self.subTest(route=route):
                self.assertEqual([r["text"] for r in self.strict_json(self.page(route))["items"]], ["kept"])
        self.assertEqual(self.form("/anno-feedback-edit", page="alpha", id="n1", text="edited")[1],
                         {"ok": True, "edited": 1})
        status, reply = self.form("/anno-removed-add", page="alpha", id="r_2", srckey="alpha", text="new", cid="c2")
        self.assertEqual((status, reply.get("deleted")), (200, None))
        self.assertEqual(self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")[1], {"ok": True})
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=alpha")["items"]], ["r_2"])

    def test_a_review_nested_too_deep_is_unreadable(self):
        # Python 3.15 parses it, then cannot write it out: it is shown as no review,
        # and like any review that cannot be read, a save never replaces it
        review = '{"planId": "alpha", "verdict": "hold", "x": %s}' % ("[" * 100000 + "]" * 100000)
        path = write(self.state, "feedback/alpha.json", review)
        self.assertIsNone(self.strict_json(self.page("/feedback"))["alpha"])
        self.page("/plan/alpha")
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "approve"})[0], 500)
        self.assertEqual(read(path), review)

    def test_submit_refuses_a_review_too_deep_to_read_back(self):
        # the hub never writes a review it would then hide and refuse to replace
        def nest(n):
            x = 0
            for _ in range(n):
                x = [x]
            return x

        status, body = self.submit({"planId": "alpha", "verdict": "hold", "notes": "retained", "x": nest(99)})
        self.assertEqual(status, 400, body)
        self.assertFalse(os.path.exists(os.path.join(self.state, "feedback", "alpha.json")))
        status, body = self.submit({"planId": "alpha", "verdict": "hold", "notes": "retained", "x": nest(98)})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get_json("/feedback")["alpha"]["notes"], "retained")
        self.assertIn("retained", self.page("/plan/alpha"))
        status, body = self.submit({"planId": "alpha", "verdict": "approve", "rev": json.loads(body)["rev"]})
        self.assertEqual(status, 200, body)

    def test_a_deep_review_of_another_plan_does_not_block_this_one(self):
        # a flattened file holding a nested plan's review: it is moved to the nested
        # plan's own name, as at 6a9f9af, however deep it is, and the bare plan saves
        write(self.root, "plans/team_leaf/plan.json", {"title": "Bare team_leaf"})
        nested = '{"planId": "team/leaf", "verdict": "hold", "x": %s}' % ("[" * 99 + "0" + "]" * 99)
        write(self.state, "feedback/team_leaf.json", nested)
        status, body = self.submit({"planId": "team_leaf", "verdict": "approve"})
        self.assertEqual(status, 200, body)
        moved = "team_leaf~%s.json" % hashlib.sha1(b"team/leaf").hexdigest()[:12]
        self.assertEqual(read(os.path.join(self.state, "feedback", moved)), nested)
        self.assertEqual(self.get_json("/feedback")["team_leaf"]["verdict"], "approve")

    def test_a_legacy_note_is_carried_over_past_a_stray_tmp_folder(self):
        write(self.state, "annotations/team_leaf.jsonl", jsonl({"id": "n_old", "srckey": "team/leaf", "text": "old"}))
        os.makedirs(os.path.join(self.state, "annotations",
                                 "team_leaf~%s.jsonl.tmp" % hashlib.sha1(b"team/leaf").hexdigest()[:12]))
        status, reply = self.form("/anno-feedback-add", page="team/leaf", srckey="team/leaf", comment="new")
        self.assertEqual((status, reply["ok"]), (200, True))
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=team/leaf")["items"]], ["old", "new"])

    def test_a_save_trims_its_page_key_as_at_base(self):
        # every save trims page and srckey, as at 60a802e (a GET does not, a known
        # limit: no page the hub serves has a padded key). So a padded key's retry
        # of a deleted note or an undone cut still settles, and a padded srckey saves
        note = dict(page="alpha ", srckey="alpha ", comment="note", cid="d" * 24)
        cut = dict(page="alpha ", srckey="alpha ", id="r_1", text="cut", cid="c1")
        nid = self.form("/anno-feedback-add", **note)[1]["id"]
        self.assertEqual(self.form("/anno-removed-add", **cut)[0], 200)
        self.assertEqual(self.form("/anno-feedback-remove", page="alpha ", id=nid)[0], 200)
        self.assertEqual(self.form("/anno-removed-undo", page="alpha ", id="r_1", cid="u1")[0], 200)
        logs = lambda: {p: read(p) for p in glob.glob(os.path.join(self.state, "annotations*", "*"))}
        before = logs()
        for path, fields in (("/anno-feedback-add", note), ("/anno-removed-add", cut)):
            status, reply = self.form(path, **fields)
            self.assertEqual((status, reply.get("deleted")), (200, True), path)
        self.assertEqual(logs(), before)
        for path, fields in (("/anno-feedback-add", dict(comment="padded", cid="e" * 24)),
                             ("/anno-removed-add", dict(id="r_2", text="padded", cid="c2"))):
            self.assertEqual(self.form(path, page="alpha", srckey="alpha ", **fields)[0], 200, path)
        for route in ("/anno-feedback", "/anno-removed"):
            self.assertEqual([r["srckey"] for r in self.get_json(route + "?page=alpha")["items"]], ["alpha"])

    def test_an_add_its_page_would_not_show_is_refused_unwritten(self):
        # a bare page shows only its own records and unowned ones: a note or cut
        # under another owner is refused before anything is written
        for path, fields in (("/anno-feedback-add", dict(comment="note", cid="d" * 24)),
                             ("/anno-removed-add", dict(id="r_1", text="cut", cid="c1"))):
            with self.subTest(path=path):
                self.assertEqual(self.form(path, page="alpha", srckey="team/leaf", **fields),
                                 (500, {"ok": False, "error": "could not save"}))
        for folder in ("annotations", "annotations-removed"):
            self.assertFalse(os.path.exists(os.path.join(self.state, folder, "alpha.jsonl")))
        for route in ("/anno-feedback?page=alpha", "/anno-removed?page=alpha"):
            self.assertEqual(self.get_json(route), {"items": []})

    def test_every_page_type_saves_under_the_key_it_reads(self):
        # each page's one annotated container names the key its body sends, so a
        # save from the real page is never refused, and its page reads it back
        write(self.state, "audits/a1.json", {"title": "Audit", "findings": []})
        write(self.root, "plans/p+q/plan.json", {"title": "Unsafe id"})
        for url in ("/plan/alpha", "/hub/team/plan/leaf", "/audit/a1", "/docs/notes", "/plan/p+q"):
            with self.subTest(url=url):
                body = self.page(url)
                page = html.unescape(re.search(r'<body data-page="([^"]*)"', body).group(1))
                srckey, = map(html.unescape, re.findall(r"data-srckey='([^']*)'", body))
                self.assertEqual(srckey, page)
                status, reply = self.form("/anno-feedback-add", page=page, srckey=srckey, comment="note")
                self.assertEqual((status, reply["ok"]), (200, True))
                status, reply = self.form("/anno-removed-add", page=page, srckey=srckey, id="r_1", text="cut")
                self.assertEqual((status, reply.get("deleted")), (200, None))
                query = "?page=" + urllib.parse.quote(page)
                self.assertEqual([n["text"] for n in self.get_json("/anno-feedback" + query)["items"]], ["note"])
                self.assertEqual([c["text"] for c in self.get_json("/anno-removed" + query)["items"]], ["cut"])

    def test_a_retried_add_answers_as_its_first_save_did(self):
        # a resend with the same client id is looked up before the owner check, so it
        # is answered from the stored note or cut, as at 60a802e, whatever its srckey
        cid = "e" * 24
        note = dict(page="alpha", srckey="alpha", comment="note", cid=cid)
        cut = dict(page="alpha", srckey="alpha", id="r_1", text="cut", cid="c1")
        self.assertEqual(self.form("/anno-feedback-add", **note)[0], 200)
        self.assertEqual(self.form("/anno-removed-add", **cut)[0], 200)
        resend = lambda path, fields: self.form(path, **dict(fields, srckey="team/leaf"))
        self.assertEqual(resend("/anno-feedback-add", note), (200, {"ok": True, "id": "fb_" + cid}))
        status, reply = resend("/anno-removed-add", cut)
        self.assertEqual((status, reply["id"], reply.get("deleted")), (200, "r_1", None))
        self.assertEqual(self.form("/anno-feedback-remove", page="alpha", id="fb_" + cid)[0], 200)
        self.assertEqual(self.form("/anno-removed-undo", page="alpha", id="r_1", cid="u1")[0], 200)
        self.assertEqual(resend("/anno-feedback-add", note), (200, {"ok": True, "id": "fb_" + cid, "deleted": True}))
        status, reply = resend("/anno-removed-add", cut)
        self.assertEqual((status, reply["id"], reply.get("deleted")), (200, "r_1", True))

    def test_a_plan_id_near_the_name_limit_saves_its_review(self):
        # a bare id keeps its exact review filename: the temporary name must not add to it
        pid = "p" * 214
        write(self.root, f"plans/{pid}/plan.json", {"title": "Long id"})
        status, body = self.submit({"planId": pid, "verdict": "hold"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get_json("/feedback")[pid]["verdict"], "hold")
        self.assertEqual(self.form("/anno-feedback-add", page=pid, srckey=pid, comment="one", cid="f" * 24)[0], 200)
        self.assertEqual(self.form("/anno-feedback-edit", page=pid, id="fb_" + "f" * 24, text="two")[1],
                         {"ok": True, "edited": 1})
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=" + pid)["items"]], ["two"])

    def test_page_keys_sharing_a_safe_name_keep_their_own_records(self):
        # p+q and p_q were both stored in p_q.jsonl, each seeing the other's unowned records
        first = dict(page="p_q", srckey="p_q", id="a", cid="c", text="first")
        self.assertEqual(self.form("/anno-removed-add", **first)[0], 200)
        self.assertEqual(self.form("/anno-removed-add", page="p+q", srckey="", id="b", cid="c", text="second")[0], 200)
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=p_q")["items"]], ["a"])
        self.assertEqual([c["id"] for c in self.get_json("/anno-removed?page=p%2Bq")["items"]], ["b"])
        status, reply = self.form("/anno-removed-add", **first)  # a retry answers its own cut
        self.assertEqual((status, reply["text"], reply.get("deleted")), (200, "first", None))
        self.assertEqual(self.form("/anno-feedback-add", page="p+q", srckey="", comment="theirs")[0], 200)
        self.assertEqual(self.form("/anno-feedback-add", page="p_q", srckey="", comment="mine")[0], 200)
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=p_q")["items"]], ["mine"])
        self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=p%2Bq")["items"]], ["theirs"])
        # a key cut short to the same 120 characters is kept apart too
        long_a, long_b = "x" * 120 + "a", "x" * 120 + "b"
        for key in (long_a, long_b):
            self.assertEqual(self.form("/anno-feedback-add", page=key, srckey=key, comment=key[-1])[0], 200)
        for key in (long_a, long_b):
            self.assertEqual([n["text"] for n in self.get_json("/anno-feedback?page=" + key)["items"]], [key[-1]])

    def test_a_shared_legacy_log_stays_whole_and_is_carried_over(self):
        # p_q.jsonl from before keeps its name and bytes; p+q reads its records from
        # it until its first save copies them to its own log
        legacy = write(self.state, "annotations/p_q.jsonl", jsonl(
            {"id": "n1", "srckey": "p_q", "text": "bare"},
            {"id": "n2", "srckey": "p+q", "text": "unsafe"},
            {"id": "n3", "text": "unowned"}))
        before = read(legacy)
        texts = lambda q: [n["text"] for n in self.get_json("/anno-feedback?page=" + q)["items"]]
        self.assertEqual((texts("p_q"), texts("p%2Bq")), (["bare", "unowned"], ["unsafe", "unowned"]))
        self.assertEqual(self.form("/anno-feedback-add", page="p+q", srckey="p+q", comment="new")[0], 200)
        self.assertEqual(self.form("/anno-feedback-remove", page="p+q", id="n2")[1], {"ok": True, "removed": 1})
        self.assertEqual((texts("p_q"), texts("p%2Bq")), (["bare", "unowned"], ["unowned", "new"]))
        self.assertEqual(read(legacy), before)

    def test_an_id_less_note_with_a_lone_surrogate_is_served(self):
        # its id is a hash of its text; an ordinary note's hash is the one it always had
        with open(write(self.state, "annotations/alpha.jsonl", ""), "wb") as fh:
            fh.write(b'{"srckey":"alpha","text":"\\ud800"}\n{"srckey":"alpha","text":"plain"}\n')
        ids = [n["id"] for n in self.get_json("/anno-feedback?page=alpha")["items"]]
        self.assertRegex(ids[0], "^f_[0-9a-f]{12}$")
        self.assertEqual(ids[1], "f_803069c774bf")
        self.page("/")

    def test_no_reply_holds_a_number_json_cannot(self):
        # hand-edited state can hold NaN, Infinity or a number too big for a float;
        # every JSON reply carries null for it, as JSON.parse refuses the others
        write(self.state, "annotations/alpha.jsonl",
              '{"id": "n1", "srckey": "alpha", "text": "t", "gstart": 1e400, "gend": NaN}\n'
              '{"id": NaN, "srckey": "alpha", "text": "u", "cids": ["%s"]}\n' % ("d" * 24))
        write(self.state, "annotations-removed/alpha.jsonl",
              '{"op": "add", "id": "r_1", "srckey": "alpha", "text": "cut", "gstart": -Infinity, '
              '"ts": Infinity, "cid": "c1"}\n')
        write(self.state, "feedback/alpha.json", '{"planId": "alpha", "verdict": "hold", "score": NaN}')
        audits = os.path.join(self.root, "audits")
        write(audits, "a1.json", '{"title": "Audit", "score": -1e999, "findings": [{"n": NaN}]}')
        notes = self.strict_json(self.page("/anno-feedback?page=alpha"))["items"]
        self.assertEqual([(n["id"], n["gstart"], n["gend"]) for n in notes], [("n1", None, None), (None, None, None)])
        self.assertEqual(self.strict_json(self.page("/anno-removed?page=alpha"))["items"][0]["gstart"], None)
        self.assertEqual(self.strict_json(self.page("/feedback"))["alpha"]["score"], None)
        # a retried add answers from the stored record
        status, _, body = self.request("POST", "/anno-removed-add", urllib.parse.urlencode(dict(
            page="alpha", id="r_1", srckey="alpha", text="cut", cid="c1")), FORM)
        self.assertEqual((status, self.strict_json(body)["ts"]), (200, None))
        status, _, body = self.request("POST", "/anno-feedback-add", urllib.parse.urlencode(dict(
            page="alpha", srckey="alpha", comment="u", cid="d" * 24)), FORM)
        self.assertEqual((status, self.strict_json(body)), (200, {"ok": True, "id": None}))
        # the stored review can still be read, so it can be replaced
        self.page("/plan/alpha")
        self.assertEqual(self.submit({"planId": "alpha", "verdict": "approve"})[0], 200)
        _, port, _ = launch(self, self.root, "--host", "127.0.0.1", "--token", TOKEN, "--audits", audits)
        status, _, body = fetch(port, "/audits", headers=self.cookie_header())
        self.assertEqual(self.strict_json(body)["a1"]["score"], None)

    def test_a_retried_cut_whose_record_has_no_time_is_answered(self):
        write(self.state, "annotations-removed/alpha.jsonl",
              json.dumps({"op": "add", "id": "r_1", "srckey": "alpha", "text": "cut me", "cid": "c1"}) + "\n")
        status, reply = self.form("/anno-removed-add", page="alpha", id="r_1", srckey="alpha", text="cut me", cid="c1")
        self.assertEqual((status, reply["id"], reply["ts"]), (200, "r_1", ""))

    def test_a_lone_surrogate_is_sent_as_a_replacement_character(self):
        # "\ud800" in a JSON file is a string Python holds but cannot encode as UTF-8
        write(self.root, "plans/lone/plan.json", '{"title": "Lone \\ud800 plan", "headline": "<p>a \\udfff b</p>"}')
        write(self.state, "feedback/alpha.json",
              '{"planId": "alpha", "verdict": "hold", "decisionNotes": {"d1": "why \\ud800"}}')
        write(self.state, "annotations/alpha.jsonl", '{"id": "n1", "srckey": "alpha", "text": "x \\ud800"}\n')
        for path, expect in (("/", "Lone \ufffd plan"), ("/plan/lone", "a \ufffd b"), ("/plan/alpha", "why \ufffd")):
            with self.subTest(path=path):
                status, headers, body = self.fetch(path)
                self.assertEqual(status, 200)
                self.assertIn(expect, body.decode("utf-8"))
        self.assertEqual(self.get_json("/anno-feedback?page=alpha")["items"][0]["text"], "x \ud800")

    def test_the_log_keeps_no_submitted_field(self):
        status, _ = self.submit({"planId": "team/deep/core", "verdict": "hold",
                                 "title": "Marker title", "notes": "marker note"})
        self.assertEqual(status, 200)
        self.form("/anno-feedback-add", page="team/deep/core", comment="marker comment")
        log = read(self.log)
        self.assertIn("[feedback] saved", log)
        for word in ("deep/core", "deep%2Fcore", "arker"):
            self.assertNotIn(word, log)

    def test_head_is_get_without_the_body(self):
        for path in ("/plan/alpha", "/", "/version?plan=alpha", "/assets/hub.js", "/healthz"):
            with self.subTest(path=path):
                # unauthenticated: the same 401 as GET, with nothing protected and no 304,
                # except /healthz, which is public and minimal
                anon = self.request("HEAD", path, auth=False, headers={"If-None-Match": "*"})
                self.assertEqual(anon[0], 200 if path == "/healthz" else 401)
                # ?token= is turned into a cookie and dropped from the URL, as for GET
                sep = "&" if "?" in path else "?"
                status, headers, body = self.request("HEAD", f"{path}{sep}token={TOKEN}", auth=False)
                self.assertEqual((status, body, headers["Location"]), (302, "", path))
                self.assertIn("SameSite=Strict", headers["Set-Cookie"])
                got = self.fetch(path, {"Accept-Encoding": "gzip"})
                status, headers, body = self.request("HEAD", path, headers={"Accept-Encoding": "gzip"})
                self.assertEqual((status, body), (200, ""))
                self.assertEqual(headers["Content-Length"], got[1]["Content-Length"])
                self.assertEqual(headers.get("ETag"), got[1].get("ETag"))
        self.assertEqual(self.request("HEAD", "/plan/nope")[0], 404)
        # the public /healthz gives details only to a valid token, HEAD or GET
        self.assertEqual(json.loads(self.get("/healthz", auth=False)[2]), {"status": "ok"})
        self.assertIn("uptime", json.loads(self.get("/healthz")[2]))

    def test_any_tag_matches_an_existing_page(self):
        self.assertEqual(self.fetch("/plan/alpha", {"If-None-Match": "*"})[0], 304)
        self.assertEqual(self.fetch("/plan/nope", {"If-None-Match": "*"})[0], 404)
        self.assertEqual(self.fetch("/plan/alpha", {"If-None-Match": "*"}, auth=False)[0], 401)

    def test_concurrent_writes(self):
        keys = ("alpha", "team/leaf", "team/deep/core")
        for key in keys:
            self.assertEqual(self.submit({"planId": key, "verdict": "hold"})[0], 200)

        def submit(i):
            return self.submit({"planId": keys[i % 3], "verdict": "approve", "notes": "n" * 20000})[0]

        def read_back(_):
            data = self.get_json("/feedback")
            return 200 if all(data[k] for k in keys) else "half-written review"

        def note(i):
            # every third add repeats the same client id
            cid = "same" if i % 3 == 0 else f"c{i}"
            return self.form("/anno-feedback-add", page="alpha", comment=f"n{i}", cid=cid)[0]

        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            jobs = [pool.submit(fn, i) for i in range(30) for fn in (submit, read_back, note)]
            self.assertEqual({job.result() for job in jobs}, {200})
        self.assertEqual(len(self.get_json("/anno-feedback?page=alpha")["items"]), 21)
        progress = json.loads(read(os.path.join(self.state, "progress.json")))
        self.assertEqual({progress[k]["verdict"] for k in keys}, {"approve"})
        with mock.patch.dict(serve.CFG, stateDir=self.state):  # names only: nothing is made elsewhere
            names = sorted(os.path.basename(serve.feedback_file_path(k)) for k in keys)
        self.assertEqual(sorted(os.listdir(os.path.join(self.state, "feedback"))), names)


class ServerCleanup(unittest.TestCase):
    """The server launch() starts is reaped even when stopping it goes wrong."""

    def stop_of(self, proc):
        """The cleanup launch() registers for a server that is this process."""
        root = tempfile.mkdtemp(prefix="prh-stop-")
        self.addCleanup(shutil.rmtree, root, True)
        log = write(root, "server.log", "running on 127.0.0.1:1\n  HUB x\n\n")
        case = mock.Mock()
        with mock.patch(__name__ + ".spawn", return_value=(proc, log)):
            launch(case, root)
        (stop, *args), _ = case.addCleanup.call_args
        return lambda: stop(*args)

    def test_a_failed_kill_still_ends_the_child(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(proc.wait, timeout=3)
        self.addCleanup(type(proc).kill, proc)
        error = PermissionError("cannot kill")
        with mock.patch.object(proc, "kill", side_effect=error):
            with self.assertRaises(PermissionError) as caught:
                self.stop_of(proc)()
        self.assertIs(caught.exception, error)
        self.assertIsNotNone(proc.returncode)  # reaped, not only signalled

    def test_one_failed_kill_is_retried(self):
        # terminate cannot stand in for it: this child ignores SIGTERM
        proc = subprocess.Popen([sys.executable, "-c",
                                 "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                 "print(flush=True); time.sleep(30)"], stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait, timeout=3)
        self.addCleanup(type(proc).kill, proc)
        self.assertTrue(select.select([proc.stdout], [], [], 10)[0], "the child never got ready")
        self.assertEqual(proc.stdout.readline(), b"\n")  # it ignores the signal from here on
        error, kill, calls = OSError("busy"), proc.kill, []

        def fails_once():
            calls.append(None)
            if len(calls) == 1:
                raise error
            kill()

        with mock.patch.object(proc, "kill", fails_once):
            with self.assertRaises(OSError) as caught:
                self.stop_of(proc)()
        self.assertIs(caught.exception, error)
        self.assertEqual(proc.returncode, -signal.SIGKILL)  # killed, and reaped

    def test_a_wait_that_times_out_is_retried_once(self):
        first, second = (subprocess.TimeoutExpired("serve.py", 3) for _ in range(2))
        for waits in ([first, 0], [first, second]):
            with self.subTest(waits=waits):
                proc = mock.Mock(**{"wait.side_effect": list(waits), "poll.return_value": None})
                with self.assertRaises(subprocess.TimeoutExpired) as caught:
                    self.stop_of(proc)()
                self.assertIs(caught.exception, first)
                self.assertEqual((proc.kill.call_count, proc.wait.call_count), (2, 2))


# a stand-in test class that notes how its process was started
RUNNER_NOTE = """
class {name}(unittest.TestCase):
    def test_note(self):
        with open(os.path.join(os.environ["NOTES"], "{name}"), "a") as fh:
            fh.write(json.dumps([os.getpid(), sys.pycache_prefix, sys._xoptions.get("cpu_count")]) + "\\n")
"""


# runs a script as a release that passes every -X option on does (3.13.17, 3.15.2)
PASSES_EVERY_X = """
import runpy, subprocess, sys
own = subprocess._args_from_interpreter_flags
subprocess._args_from_interpreter_flags = lambda: own() + [
    arg for name, value in sys._xoptions.items() for arg in ("-X", f"{name}={value}")]
runpy.run_path(sys.argv[1], run_name="__main__")
"""


class Runner(unittest.TestCase):
    """run_tests.py, on a folder of stand-in test files, and who calls it."""

    def test_one_process_a_file_and_one_for_the_slow_class(self):
        root = os.path.realpath(tempfile.mkdtemp(prefix="prh-runner-"))
        self.addCleanup(shutil.rmtree, root, True)
        for module, names in (("test_hub", ("HttpSmoke", "Other")), ("test_more", ("More",))):
            write(root, f"scripts/{module}.py", "import json, os, sys, unittest\n"
                  + "".join(RUNNER_NOTE.format(name=name) for name in names))
        runner = shutil.copy(os.path.join(HERE, "run_tests.py"), os.path.join(root, "scripts"))
        caller, noted = os.path.join(root, "caller"), os.path.join(root, "notes")
        os.makedirs(caller)
        for release, launcher in (("this one", []), ("passes every -X on", ["-c", PASSES_EVERY_X])):
            with self.subTest(release=release):
                shutil.rmtree(noted, True)
                os.makedirs(noted)
                done = subprocess.run(
                    [sys.executable, "-X", "pycache_prefix=cache", "-X", "cpu_count=3", *launcher, runner],
                    cwd=caller, env=dict(os.environ, NOTES=noted), capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("OK: 2 test files", done.stdout)
                notes = {name: [json.loads(line) for line in read(os.path.join(noted, name)).splitlines()]
                         for name in ("HttpSmoke", "Other", "More")}
                self.assertEqual({name: len(runs) for name, runs in notes.items()}, dict.fromkeys(notes, 1))
                self.assertEqual(len({runs[0][0] for runs in notes.values()}), 3)  # three processes
                self.assertEqual({(prefix, cpus) for [(_, prefix, cpus)] in notes.values()},
                                 {(os.path.join(caller, "cache"), "3")})

    def test_the_skill_smoke_closes_http_errors(self):
        # Keep errors alive so Python versions that close them on collection
        # without a ResourceWarning still have to pass the same check.
        done = subprocess.run([sys.executable, "-W", "error::ResourceWarning", "-c", """
import urllib.error
import urllib.parse
import urllib.request
import validate_skill

errors = []
urlopen = urllib.request.urlopen

def track_errors(url, **kwargs):
    parts = urllib.parse.urlsplit(url)
    if parts.path == failed_probe:
        url = parts._replace(path="/missing-smoke-probe").geturl()
    try:
        return urlopen(url, **kwargs)
    except urllib.error.HTTPError as error:
        errors.append(error)
        raise

urllib.request.urlopen = track_errors
failed_probe = None
status = validate_skill.main()
if status:
    raise SystemExit(status)

def count_open():
    unclosed = sum(not error.fp.closed for error in errors)
    errors.clear()
    return unclosed

unclosed = {"asset probes": count_open()}
for failed_probe in ("/healthz", "/", "/plan/api-versioning", "/audit/operator-precedence-sweep"):
    try:
        validate_skill.smoke_server()
    except urllib.error.HTTPError as error:
        assert error.code == 404
    else:
        raise AssertionError(f"Failing {failed_probe} did not raise HTTPError")
    unclosed[failed_probe] = count_open()
if any(unclosed.values()):
    raise SystemExit(f"Smoke left HTTPError responses open: {unclosed}")
""", "--smoke", "--no-tests"], cwd=HERE, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("ResourceWarning", done.stderr)

    def test_the_skill_smoke_runs_every_test_file(self):
        spec = importlib.util.spec_from_file_location("validate_skill", os.path.join(HERE, "validate_skill.py"))
        validate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validate)
        with mock.patch.object(validate, "run_checked") as run:
            validate.run_test_suite()
        run.assert_called_once_with([sys.executable, "scripts/run_tests.py"])
        # CI has run the suite already, and wants only the server smoke
        for flags, runs in ((["--smoke"], 1), (["--smoke", "--no-tests"], 0)):
            with self.subTest(flags=flags), mock.patch.object(sys, "argv", ["validate_skill.py", *flags]), \
                    mock.patch.object(validate, "run_checked"), \
                    mock.patch.object(validate, "smoke_server") as smoke, \
                    mock.patch.object(validate, "run_test_suite") as suite, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(validate.main(), 0)
                self.assertEqual((smoke.call_count, suite.call_count), (1, runs))


def headers_with(cookie=None):
    headers = http.client.HTTPMessage()
    if cookie:
        headers["Cookie"] = cookie
    return headers


class TokenComparison(ProjectCase):
    def test_query_fields_split_on_ampersand_only_on_every_python(self):
        handler_module = sys.modules[serve.HubHandler.__module__]
        parse_qs = urllib.parse.parse_qs

        def as_python_3_9_0(query, *args, **kwargs):
            return parse_qs(query.replace(";", "&"), *args, **kwargs)

        with mock.patch.object(urllib.parse, "parse_qs", as_python_3_9_0):
            for query in (f"x=1;token={TOKEN}", f"token={TOKEN};x=1", f";token={TOKEN}"):
                with self.subTest(query=query):
                    request = mock.Mock(path="/?" + query)
                    self.assertFalse(handler_module._query_authorised(request, TOKEN))
            path = f"/?a;b=1&token={TOKEN}&c=;d"
            self.assertTrue(handler_module._query_authorised(mock.Mock(path=path), TOKEN))
            self.assertEqual(handler_module._without_token(path), "/?a;b=1&c=;d")

    def test_public_healthz_loads_no_plans_or_theme(self):
        handler_module = sys.modules[serve.HubHandler.__module__]
        for token in (None, TOKEN):
            serve.CFG["token"] = token
            request = mock.Mock(path="/healthz", headers=headers_with())
            unused = mock.Mock(side_effect=AssertionError("loaded for a public probe"))
            with self.subTest(token=token), mock.patch.multiple(
                    handler_module, load_plans=unused, load_theme_css=unused):
                serve.HubHandler.do_GET(request)
                request._send.assert_called_once_with(200, '{"status":"ok"}', "application/json")

    def test_tokens_are_compared_in_constant_time(self):
        handler_module = sys.modules[serve.HubHandler.__module__]
        serve.CFG["token"] = TOKEN
        for request in (mock.Mock(path="/", headers=headers_with("prh_token=" + TOKEN)),
                        mock.Mock(path="/?token=" + TOKEN, headers=headers_with())):
            with mock.patch.object(handler_module.hmac, "compare_digest", return_value=False) as compare:
                self.assertFalse(handler_module._check_auth(request))
            self.assertIn(mock.call(TOKEN.encode(), TOKEN.encode()), compare.call_args_list)


class BindDefault(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="prh-bind-")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "plans"))
        self.state = os.path.join(self.root, "state")

    def test_default_host(self):
        for args, expected in (((None, None, False), "127.0.0.1"), ((None, "", False), "127.0.0.1"),
                               ((None, "t", False), "0.0.0.0"), ((None, None, True), "0.0.0.0"),
                               (("127.0.0.1", "t", True), "127.0.0.1"),
                               (("192.0.2.1", None, False), "192.0.2.1")):
            with self.subTest(args=args):
                self.assertEqual(serve.default_host(*args), expected)

    def test_shipped_config_leaves_the_host_to_the_default(self):
        with open(os.path.join(os.path.dirname(HERE), "plan-review-hub.config.json")) as fh:
            self.assertIsNone(json.load(fh)["host"])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(serve.load_config()["host"])

    def test_warning_only_beyond_loopback(self):
        for bound in ("0.0.0.0", "192.0.2.1"):
            self.assertIn("WARNING: no token", serve.access_note(bound))
        self.assertNotIn("WARNING", serve.access_note("127.0.0.1"))

    def test_a_port_flag_beats_a_bad_PLAN_HUB_PORT(self):
        # launch passes --port 0
        _, _, log = launch(self, self.root, env_extra={"PLAN_HUB_PORT": "not-a-port"})
        self.assertIn("running on 127.0.0.1:", read(log))

    def test_a_bad_port_that_wins_is_refused(self):
        argv = ["serve.py", "--host", "127.0.0.1", "--state", self.state]
        for env, configured, expected in (
                ({"PLAN_HUB_PORT": "not-a-port"}, 18801, "PLAN_HUB_PORT must be a whole number"),
                ({"PLAN_HUB_PORT": "70000"}, 18801, "PLAN_HUB_PORT must be a whole number"),
                ({}, "18801", "the config file's port must be a whole number")):
            with self.subTest(env=env, configured=configured), mock.patch.dict(os.environ, env), \
                    mock.patch.dict(serve.CFG, port=configured), mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(serve, "HubServer", side_effect=AssertionError("would listen")):
                if not env:
                    os.environ.pop("PLAN_HUB_PORT", None)
                with self.assertRaises(SystemExit) as caught:
                    serve.main()
                self.assertIn("plan-review-hub: " + expected, str(caught.exception.code))

    def test_start_up_looks_up_no_name(self):
        # a slow resolver would hold up every start: see HubServer.server_bind
        argv = ["serve.py", "--host", "127.0.0.1", "--port", "0", "--state", self.state]
        with mock.patch.dict(serve.CFG, plansDir=os.path.join(self.root, "plans"), token=None), \
                mock.patch.object(sys, "argv", argv), \
                mock.patch.object(serve.HubServer, "serve_forever", lambda self: None), \
                mock.patch.object(socket, "getfqdn", side_effect=AssertionError("looked up a name")) as lookup, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            serve.main()
        self.assertIn("running on 127.0.0.1:", out.getvalue())
        lookup.assert_not_called()

    def test_without_a_token_only_this_machine_and_how_to_open_it(self):
        _, _, log = launch(self, self.root)
        output = read(log)
        self.assertIn("running on 127.0.0.1:", output)
        self.assertIn("For LAN access restart with --token auto", output)
        self.assertIn("--lan", output)
        self.assertNotIn("WARNING", output)

    def test_an_explicit_host_wins(self):
        _, _, log = launch(self, self.root, "--token", TOKEN, env_extra={"PLAN_HUB_HOST": "127.0.0.1"})
        self.assertIn("running on 127.0.0.1:", read(log))

    def test_a_read_only_state_folder_still_serves_without_a_token(self):
        # as at a4f3562: a hub with no token writes nothing new to a used state on start.
        # The state is made by hand, holding only what a hub before this one wrote.
        if os.geteuid() == 0:
            raise unittest.SkipTest("root ignores the folder's mode")
        os.makedirs(os.path.join(self.state, "feedback"))
        write(self.state, "hub-id", "0123456789abcdef")
        tokens.mark_made_for(self.state, "hub-id")
        os.chmod(self.state, 0o555)
        self.addCleanup(os.chmod, self.state, 0o755)
        _, port, _ = launch(self, self.root)
        self.assertEqual(fetch(port, "/")[0], 200)

    def test_healthz_without_a_token_gives_no_details(self):
        _, port, _ = launch(self, self.root)
        for path, headers in (("/healthz", {}), ("/healthz?token=x", {}),
                              ("/healthz", {"Cookie": "prh_token=x"})):
            with self.subTest(path=path, headers=headers):
                status, _, body = fetch(port, path, headers=headers)
                self.assertEqual((status, body), (200, '{"status":"ok"}'))

    def test_token_auto(self):
        _, port, log = launch(self, self.root, "--token", "auto", "--host", "127.0.0.1")
        path = os.path.join(self.state, "token")
        token = read(path).strip()
        self.assertEqual(len(token), 24)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(read(path + ".for").strip(), os.path.realpath(self.state))
        self.assertEqual(tokens.read_token(self.state), token)
        self.assertEqual(fetch(port, "/")[0], 401)
        status, headers, _ = fetch(port, "/?token=" + token)
        self.assertEqual((status, headers["Location"]), (302, "/"))
        self.assertEqual(fetch(port, "/", headers={"Cookie": "prh_token=" + token})[0], 200)
        self.assertNotIn(token, read(log))
        _, _, again = launch(self, self.root, "--token", "auto", "--host", "127.0.0.1")
        self.assertEqual(read(path).strip(), token)  # kept, so reviewers stay signed in
        self.assertNotIn(token, read(again))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_token_auto_offers_git_no_token_file_and_runs_no_git(self):
        def git(*args):  # the test's own git, with none of this machine's settings
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CEILING_DIRECTORIES=os.path.dirname(self.root))
            return subprocess.run(["git", "-c", "maintenance.auto=false", *args], cwd=self.root,
                                  env=env, capture_output=True, text=True, check=True).stdout

        trap = tempfile.mkdtemp(prefix="prh-no-git-")  # a git that leaves a mark if run
        self.addCleanup(shutil.rmtree, trap, True)
        write(trap, "git", f"#!/bin/sh\necho ran >> '{trap}/git-ran'\nexit 1\n")
        os.chmod(os.path.join(trap, "git"), 0o755)
        git("init", "-q")
        launch(self, self.root, "--token", "auto", "--host", "127.0.0.1",
               env_extra={"PATH": trap + os.pathsep + os.environ["PATH"]})
        self.assertFalse(os.path.exists(os.path.join(trap, "git-ran")), "serve.py ran git")
        status = {line[3:] for line in git("status", "--porcelain", "-uall").splitlines()}
        added = {line[5:-1] for line in git("add", "-A", "--dry-run").splitlines()}
        self.assertEqual(status, added)
        self.assertIn("state/.gitignore", status)  # the state folder itself is not hidden
        self.assertTrue(os.path.isfile(os.path.join(self.state, "token")))
        self.assertEqual([p for p in status if os.path.basename(p).startswith("token")], [])

    @unittest.skipUnless(shutil.which("git") and os.name == "posix", "needs git and modes")
    def test_token_auto_gitignore_is_readable_by_git_whatever_the_umask(self):
        def git(*args):  # the test's own git, with none of this machine's settings
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CEILING_DIRECTORIES=os.path.dirname(self.root))
            return subprocess.run(["git", "-c", "maintenance.auto=false", *args], cwd=self.root,
                                  env=env, capture_output=True, text=True, check=True).stdout

        git("init", "-q")
        os.makedirs(self.state)  # made first, so git can list it under any umask
        for umask, mode in ((0o400, 0o644), (0o077, 0o600)):
            with self.subTest(umask=oct(umask)):
                for name in os.listdir(self.state):  # the last start's files
                    path = os.path.join(self.state, name)
                    if os.path.isdir(path):
                        os.chmod(path, 0o700)
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                write(self.root, "server.log", "")  # the test's log, readable by the test
                old = os.umask(umask)
                try:
                    proc, _, _ = launch(self, self.root, "--token", "auto", "--host", "127.0.0.1")
                finally:
                    os.umask(old)
                stop_server(proc)
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.state, ".gitignore")).st_mode),
                                 mode)
                status = {line[3:] for line in git("status", "--porcelain", "-uall").splitlines()}
                added = {line[5:-1] for line in git("add", "-A", "--dry-run").splitlines()}
                self.assertEqual(status, added)
                self.assertIn("state/.gitignore", status)
                self.assertEqual([p for p in status if os.path.basename(p).startswith("token")], [])

    def test_explicit_tokens_write_no_gitignore(self):
        secret = write(self.root, "secret", "from-a-file-0123456789\n")
        for flags, env in ((["--token", TOKEN], {}), (["--token-file", secret], {}),
                           ([], {"PLAN_HUB_TOKEN": TOKEN})):
            with self.subTest(flags=flags, env=env):
                launch(self, self.root, "--host", "127.0.0.1", *flags, env_extra=env)
                self.assertFalse(os.path.exists(os.path.join(self.state, ".gitignore")))
                self.assertFalse(os.path.exists(os.path.join(self.state, "token")))

    def test_token_file_keeps_the_token_out_of_argv_and_opens_the_lan(self):
        token = "from-a-file-0123456789"
        path = write(self.root, "secret", token + "\n")
        proc, port, log = launch(self, self.root, "--token-file", path)
        self.assertIn("running on 0.0.0.0:", read(log))
        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(proc.pid)],
                              capture_output=True, text=True, check=True).stdout
        self.assertIn("--token-file", args)
        self.assertNotIn(token, args)
        self.assertEqual(fetch(port, "/")[0], 401)
        self.assertEqual(fetch(port, "/", headers={"Cookie": "prh_token=" + token})[0], 200)
        self.assertNotIn(token, read(log))

    def test_token_from_the_environment_and_awkward_characters(self):
        token = 'a b;c"d%e+f\u00e9'
        _, port, _ = launch(self, self.root, "--host", "127.0.0.1", env_extra={"PLAN_HUB_TOKEN": token})
        status, headers, _ = fetch(port, "/?token=" + urllib.parse.quote(token, safe=""))
        self.assertEqual(status, 302)
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertEqual(fetch(port, "/", headers={"Cookie": cookie})[0], 200)
        self.assertIsNone(hubctl.healthz("127.0.0.1", port, token)[0])

    def test_a_bad_token_file_never_yields_an_open_hub(self):
        empty = write(self.root, "empty", "\n")
        hubs = []  # started together, each with its own log
        for flags, env in ((["--token-file", empty], {}),
                           (["--token-file", empty + ".missing"], {}),
                           (["--token-file", self.root], {}),  # unreadable: a directory
                           (["--token-file", empty, "--token", "x"], {}),
                           (["--token-file", ""], {}),
                           (["--token-file="], {"PLAN_HUB_TOKEN": "inherited"})):
            # loopback, so a regression here never opens a hub to the network
            proc, log = spawn(self.root, "--host", "127.0.0.1", *flags, env_extra=env,
                              log_name=f"server{len(hubs)}.log")
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            hubs.append((flags, proc, log))
        for flags, proc, log in hubs:
            with self.subTest(flags=flags):
                self.assertNotEqual(proc.wait(timeout=5), 0)
                self.assertNotIn("running on", read(log))
                if "--token" not in flags:  # argparse refuses that pair itself
                    self.assertIn("plan-review-hub: ", read(log))
                    self.assertIn("token file", read(log))


if __name__ == "__main__":
    unittest.main()
