#!/usr/bin/env python3
"""Tests for a review plan's page: its changed files' views, badges, the fallback,
snapshot containment and escaping (prh/review.py through pages.render_plan).

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_review_page.py
"""

import ast
import difflib
import html
import html.parser
import inspect
import json
import os
import random
import re
import shutil
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import loader, pages, state  # noqa: E402
from test_diff import Spy, check_unified  # noqa: E402

SMALL_BEFORE = "# T\n\nThe **quick** fox.\n\n- one\n- two\n\nGone.\n"
SMALL_AFTER = "# T\n\nThe **slow** fox.\n\n- two\n- one\n\n| A |\n|---|\n"
VIEWS = ("<div class='rv'><input type='radio' name='v{n}' id='v{n}c' class='vc' checked>"
         "<label for='v{n}c'>Changes</label><input type='radio' name='v{n}' id='v{n}s' class='vs'>"
         "<label for='v{n}s'>Side by side</label><input type='radio' name='v{n}' id='v{n}a' class='va'>"
         "<label for='v{n}a'>After</label><input type='radio' name='v{n}' id='v{n}b' class='vb'>"
         "<label for='v{n}b'>Before</label>")
# the golden: alignment (an edited paragraph, a moved bullet, a new table, a deleted
# paragraph), word diffs inside formatting, and each side's root in its own order
SMALL_GOLDEN = (
    VIEWS.format(n=1) + "<div class='rd'>"
    "<div class='rs rb'{rb}><i class='rh' data-h='Before'></i><h3 class='md-h'>T</h3>"
    "<p class='x'>The <strong><del>quick</del></strong> fox.</p><div class='ph'></div>"
    "<div class='li d0' data-m='&bull;'>one</div><div class='ph'></div><div class='ph'></div>"
    "<div class='li d0 m' data-m='&bull;'>two</div><p class='d'>Gone.</p></div>"
    "<div class='rs ra'{ra}><i class='rh' data-h='After'></i><h3 class='md-h'>T</h3>"
    "<p class='x'>The <strong><del data-t='quick'></del><ins>slow</ins></strong> fox.</p>"
    "<div class='li d0 m' data-m='&bull;'>two</div><div class='li d0' data-m='&bull;'>one</div>"
    "<div class='tr th n'><span>A</span></div><div class='tr sep n'></div>"
    "<div class='g f' data-t='two'></div><div class='g' data-t='Gone.'></div></div></div></div>")
CODE_GOLDEN = (
    VIEWS.format(n=2) + "<div class='rd code'>"
    "<div class='rs rb'{rb}><i class='rh' data-h='Before'></i><div class='hh' data-h='@@ -1,3 +1,4 @@'></div>"
    "<div class='cl'><i data-o='1'></i>a\n</div><div class='cl x'><i data-o='2'></i>b\n</div>"
    "<div class='cl'><i data-o='3'></i>c\n</div><div class='ph'></div></div>"
    "<div class='rs ra'{ra}><i class='rh' data-h='After'></i><div class='hh' data-h='@@ -1,3 +1,4 @@'></div>"
    "<div class='cl'><i data-o='1' data-n='1'></i>a\n</div>"
    "<div class='cl x' data-t='    2      b'><i data-n='2'></i>B\n</div>"
    "<div class='cl'><i data-o='3' data-n='3'></i>c\n</div><div class='cl n ne'><i data-n='4'></i>d</div>"
    "</div></div></div>")


# what a file shows when its budget runs out: its unified diff, or a new file's text
PLAIN = ("<p class='alert alert-warning'>This file is shown as a plain unified diff: it has more than 5,000 "
         "changed lines, or its views would take too long to draw.</p><details class='fb'><summary>Show the "
         "unified diff</summary><pre class='code-block' data-srckey='rev#u:{path}' data-srclabel='{path} (diff)'>"
         "<code>{text}</code></pre></details>")
PLAIN_NEW = ("<p class='alert alert-warning'>This file is shown as plain text: its Markdown would take too long "
             "to draw.</p>")


class Roots(html.parser.HTMLParser):
    """The text of each element whose class list holds "rs": {"rb": [...], "ra": [...]}."""

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.texts, self.depth, self.side = {"rb": [], "ra": []}, 0, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        if self.side:
            self.depth += tag not in ("input", "hr", "br", "img")
        elif "rs" in classes:
            self.side, self.depth = classes[1], 1
            self.texts[self.side].append("")

    def handle_endtag(self, tag):
        if self.side:
            self.depth -= 1
            if not self.depth:
                self.side = None

    def handle_data(self, data):
        if self.side:
            self.texts[self.side][-1] += data


class ReviewPageCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="prh-review-page-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.plans = os.path.join(self.root, "plans")
        patch = mock.patch.dict(loader.CFG, {"plansDir": self.plans, "stateDir": os.path.join(self.root, "state"),
                                             "auditsDir": None, "source": "generic", "title": None})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, rel, text, plan="rev"):
        path = os.path.join(self.plans, plan, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path

    def entry(self, path, before, after, **extra):
        """A modified file's entry, its two snapshots written."""
        if before is not None:
            self.write("before/" + path, before)
        if after is not None:
            self.write("after/" + path, after)
        return dict({"path": path, "status": "M", "before": "before/" + path if before is not None else None,
                     "after": "after/" + path if after is not None else None}, **extra)

    def page(self, docs, kind="review", plan="rev"):
        self.write("summary.md", "# Review summary\n\nOne commit.\n", plan)
        self.write("plan.json", json.dumps({"id": plan, "kind": kind, "title": "Review: t3/x",
                                            "docs": ["summary.md"] + docs}), plan)
        plans = loader._load_generic(self.plans)
        return pages.render_plan([p for p in plans if p["id"] == plan][0], plans, "")

    def section(self, page, n):
        m = re.search(r"<details class='spec-section card rf' id='doc-%d'[^>]*>(.*?)</details>(?=<details|</div>)" % n,
                      page, re.S)
        self.assertTrue(m, n)
        return m.group(1)


class ViewsTests(ReviewPageCase):
    def test_branch_summary_label_comes_only_from_plan_json(self):
        name = "snapshots-" + "a" * 32
        original = self.write(name + "/summary.md", "From the look-alike path\n")
        self.write(name + "/manifest.json", '{"docs": ["' + name + '/summary.md"]}')
        self.write("chosen.md", "Chosen in the plan\n")
        plan = {"id": "rev", "kind": "review", "title": "Review", "docs": [name + "/summary.md", "chosen.md"],
                "review": {"generation": {"id": "a" * 32, "summary": "chosen.md"}}}
        self.write("plan.json", json.dumps(plan))
        plans = loader._load_generic(self.plans)
        page = pages.render_plan(plans[0], plans, "")
        sections = re.findall(r"<details class='spec-section card' id='doc-\d+'[^>]*>(.*?)</details>", page, re.S)
        self.assertEqual(len(sections), 2)
        self.assertIn("From the look-alike path", sections[0])
        self.assertNotIn("<summary>Branch summary</summary>", sections[0])
        self.assertIn("<summary>Branch summary</summary>", sections[1])
        self.assertIn("Chosen in the plan", sections[1])
        self.assertEqual(page.count("<summary>Branch summary</summary>"), 1)
        self.assertTrue(os.path.isfile(original))

    def test_new_markdown_frontmatter_is_a_card_with_the_same_note_text(self):
        fields = 'title: "A new article"\ntags: [shell, git]\n'
        page = self.page([self.entry("article.md", None, "---\n" + fields + "---\n\n# Body\n", status="A")])
        section = self.section(page, 1)
        self.assertIn("/card.css", page)
        self.assertIn("<p class='fm'>", section)
        self.assertEqual(section.count("class='fm-k'"), 2)
        self.assertNotIn("<pre", section)
        self.assertEqual(Roots(section).texts["ra"], [fields + "Body"])

    def test_markdown_views_golden(self):
        page = self.page([self.entry("n.md", SMALL_BEFORE, SMALL_AFTER)])
        rb, ra = re.search(r"<div class='rs rb'([^>]*)>", page).group(1), re.search(r"<div class='rs ra'([^>]*)>", page).group(1)
        self.assertIn(SMALL_GOLDEN.format(rb=rb, ra=ra), page)

    def test_code_diff_golden(self):
        page = self.page([self.entry("x.md", "a\n", "b\n"), self.entry("c.py", "a\nb\nc\n", "a\nB\nc\nd")])
        rb = re.findall(r"<div class='rs rb'([^>]*)>", page)[1]
        ra = re.findall(r"<div class='rs ra'([^>]*)>", page)[1]
        self.assertIn(CODE_GOLDEN.format(rb=rb, ra=ra), page)

    def test_a_table_cell_in_a_diff_keeps_its_escaped_pipe_as_typed(self):
        # #86: plan pages show "\\|" as a pipe, but the diff views keep main's cell text, so
        # notes saved on them are found in the same words; their cells already split as GFM
        table = "| A | B |\n|---|---|\n| `a\\|b` | %s \\| done |\n"
        for before, after, status in ((table % "open", table % "shut", "M"), (None, table % "shut", "A")):
            with self.subTest(status=status):
                section = self.section(self.page([self.entry("t.md", before, after, status=status)]), 1)
                self.assertEqual(Roots(section).texts["ra"], ["ABa\\|bshut \\| done"])
                self.assertNotIn("data-v1", section)

    def test_words_come_from_the_engine_and_its_budget(self):
        # the renderer never word-diffs on its own: it draws diff_markdown's words,
        # compared as the reader sees them (here, without the ** markers)
        from prh import diff, review
        before = "Keep **this** line and that one.\n\n| A | B |\n|---|---|\n| one | two |\n"
        after = "Keep **these** lines and that one.\n\n| A | B |\n|---|---|\n| one | three |\n"
        res = diff.diff_markdown(before, after, shown=lambda b: review._seen(b, diff.Budget()))
        words = [o["words"] for o in res["ops"] if o["op"] == "replace"]
        self.assertEqual(words[0], [[("equal", "Keep "), ("del", "this line"), ("ins", "these lines"),
                                     ("equal", " and that one.")]])
        self.assertEqual(words[1], [[("equal", "one")], [("del", "two"), ("ins", "three")]])
        with mock.patch.object(diff, "word_diff", side_effect=AssertionError("renderer word-diffed")):
            page = self.page([self.entry("w.md", before, after)])
        self.assertTrue("<strong><del>this</del></strong><del> line</del>" in page)
        self.assertTrue("<span><del data-t='two'></del><ins>three</ins></span>" in page)
        # a block over the cap is one whole replace
        long_before, long_after = "x " * 1500 + "old\n", "x " * 1500 + "new\n"
        page = self.page([self.entry("l.md", long_before, long_after)])
        self.assertTrue("<p class='x'><del>%s</del></p>" % long_before[:-1] in page)

    def test_changes_is_the_default_view_of_every_file(self):
        page = self.page([self.entry("a.md", "x\n", "y\n"), self.entry("b.py", "x\n", "y\n")])
        radios = re.findall(r"<input type='radio' name='v(\d)' id='v\d(\w)' class='v\w'( checked)?>", page)
        self.assertEqual([(n, v) for n, v, checked in radios if checked], [("1", "c"), ("2", "c")])
        self.assertEqual(len(radios), 8)

    def test_hidden_context_folds_into_both_roots(self):
        before = "".join("line %d\n" % i for i in range(40))
        page = self.page([self.entry("c.txt", before, before.replace("line 20\n", "line twenty\n"))])
        folds = re.findall(r"<details class='hid' data-g='(\d)'><summary data-h='([^']*)'></summary>", page)
        self.assertEqual(folds, [("1", "17 hidden lines"), ("2", "16 hidden lines")] * 2)
        self.assertIn("<div class='hh' data-h='@@ -18,7 +18,7 @@'></div>", page)

    def test_each_root_holds_only_its_own_side(self):
        # the after root's text depends on the after file alone, whatever the before was
        after = "# Plan\n\nKeep **this** line.\n\n- a\n- b\n\n```\ncode\n```\n"
        texts = []
        for before in ("# Plan\n\nKeep that line.\n", "Other.\n\n- b\n- a\n- c\n\n```\nold\n```\n", "x\n"):
            texts.append(Roots(self.page([self.entry("d.md", before, after)])).texts)
            shutil.rmtree(self.plans)
        self.assertEqual(len({t["ra"][0] for t in texts}), 1, [t["ra"] for t in texts])
        self.assertEqual(texts[0]["ra"][0], "Plan" "Keep this line." "a" "b" "code\n")
        self.assertEqual(texts[0]["rb"][0], "Plan" "Keep that line.")
        self.assertEqual(texts[1]["rb"][0], "Other." "b" "a" "c" "old\n")

    def test_a_moved_and_edited_fence_shows_its_line_diff(self):
        before = "Intro here.\n\n```sh\nmake build\n\nmake test\n```\n\n# B\n\nOther words.\n"
        after = "Intro here.\n\n# B\n\nOther words.\n\n```sh\nmake build\nmake test\n```\n"
        page = self.page([self.entry("f.md", before, after)])
        self.assertIn("<pre class='code-block m x'><code>make build\n<del class='l' data-t=''></del>make test\n</code></pre>", page)
        self.assertIn("<pre class='code-block m x'><code>make build\n<del class='l'>\n</del>make test\n</code></pre>", page)

    def test_line_endings_show_where_they_change(self):
        page = self.page([self.entry("w.txt", "a\r\nb\r\n", "a\r\nb\n")])
        self.assertIn("<div class='cl x'><i data-o='2'></i>b<del>␍</del>\n</div>", page)
        self.assertIn("<div class='cl'><i data-o='1' data-n='1'></i>a\n</div>", page)


# every control character but LF (TAB among them), and what each is shown as
CONTROLS = "".join(chr(c) for c in range(32) if c != 10) + "\x7f"
PICTURES = "".join("\t" if c == 9 else chr(0x2400 + c) for c in range(32) if c != 10) + "\u2421"


class ControlCharacterTests(ReviewPageCase):
    """A control character shows as its picture wherever a file's text is drawn: a
    browser would drop a NUL, read a CR as a line break and draw nothing for the rest."""

    def drawn(self, path, before, after, units=None):
        from prh import diff, review
        with mock.patch.object(diff, "MAX_WORK", diff.MAX_WORK if units is None else units):
            if before is None:
                return review._new.__wrapped__(path, after, "rev")
            return review._views.__wrapped__(path, before, after, "rev", 1)

    def test_the_fallback_keeps_a_nul_and_a_cr_that_ends_the_file(self):
        # neither side ends in a newline: the CR before the marker's newline is the file's
        out = self.drawn("x.py", "old\0\rinside\r", "new\0\rinside\r", 0)
        self.assertEqual(out, PLAIN.format(path="x.py", text=(
            "--- before\n+++ after\n@@ -1 +1 @@\n-old␀␍inside␍\n\\ No newline at end of file\n"
            "+new␀␍inside␍\n\\ No newline at end of file\n")))
        # a line's own CR (before its LF) is still dropped, and one before that shown
        out = self.drawn("x.py", "a\r\nb\r\r\nc\r", "a\r\nB\r\r\nc\r", 0)
        self.assertIn("<code>--- before\n+++ after\n@@ -1,3 +1,3 @@\n a\n-b␍\n+B␍\n c␍\n\\ No newline at end of file\n"
                      "</code>", out)
        # a line of the file that reads like the marker is not taken for it
        out = self.drawn("x.py", "a\r\n\\ No newline at end of file\n", "b\r\n\\ No newline at end of file\n", 0)
        self.assertIn("\n-a\n+b\n \\ No newline at end of file\n</code>", out)

    def test_every_control_character_shows_as_its_picture(self):
        line = "x " + CONTROLS + " y"
        shown = "x " + PICTURES + " y"
        raw = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
        cases = {
            "a code line, edited": ("c.py", "a\n" + line + " old\n", "a\n" + line + " new\n"),
            "a code line, unchanged": ("c.py", line + "\nold\n", line + "\nnew\n"),
            "a hidden code line": ("c.py", line + "\n" + "l\n" * 9 + "old\n", line + "\n" + "l\n" * 9 + "new\n"),
            "a paragraph, edited": ("d.md", "Old " + line + " end.\n", "New " + line + " end.\n"),
            "a paragraph, unchanged": ("d.md", "# T\n\n" + line + "\n\nold\n", "# T\n\n" + line + "\n\nnew\n"),
            "a paragraph with markup": ("d.md", "*a* " + line + " old\n", "*a* " + line + " new\n"),
            "a deleted paragraph": ("d.md", "# T\n\n" + line + "\n\nkept\n", "# T\n\nkept\n"),
            "a table cell": ("d.md", "| a | " + line + " |\n|---|---|\n| old | 1 |\n", "| a | " + line + " |\n|---|---|\n| new | 1 |\n"),
            "a fence, unchanged": ("d.md", "```\n" + line + "\n```\n\nold\n", "```\n" + line + "\n```\n\nnew\n"),
            "a fence line, edited": ("d.md", "```\n" + line + " old\nkept\n```\n", "```\n" + line + " new\nkept\n```\n"),
            "frontmatter": ("d.md", "---\nk: " + line + "\n---\nold\n", "---\nk: " + line + "\n---\nnew\n"),
            "a new Markdown file": ("n.md", None, "# T\n\n" + line + "\n\n```\n" + line + "\n```\n"),
            "a new code file": ("n.py", None, line + "\n")}
        for name, (path, before, after) in cases.items():
            for units in (None, 0):
                out = self.drawn(path, before, after, units)
                rich = "class='rd" in out
                self.assertEqual(rich, units is None and not (before is None and path == "n.py"), name)
                self.assertIsNone(raw.search(out), (name, units))
                if rich or name != "a hidden code line":  # (a plain diff leaves that line out)
                    self.assertIn(shown, _text(out), (name, units))

    def test_a_cr_that_ends_an_unchanged_last_line_shows_in_the_views(self):
        # the line has no newline, so its CR is not a line ending: on a changed line it
        # showed already, and now on an unchanged or hidden one too
        out = self.drawn("x.py", "a\nlast\r", "A\nlast\r")
        self.assertEqual(out.count("<div class='cl'><i data-o='2'></i>last␍\n</div>"), 1)
        self.assertEqual(out.count("<div class='cl'><i data-o='2' data-n='2'></i>last␍\n</div>"), 1)
        out = self.drawn("x.py", "a\n" + "l\n" * 9 + "last\r", "A\n" + "l\n" * 9 + "last\r")
        self.assertEqual(out.count("last␍\n</div></details>"), 2)
        # a line that ends in CR LF is unchanged: its CR stays out of an unchanged line
        out = self.drawn("x.py", "a\r\nlast\r\n", "A\r\nlast\r\n")
        self.assertIn("<div class='cl'><i data-o='2' data-n='2'></i>last\n</div>", out)
        # an edited fence's lines are drawn the same way
        out = self.drawn("x.md", "```\na\nlast\r", "```\nA\nlast\r")
        self.assertIn("<del class='l'>a\n</del>last␍\n</code></pre>", out)
        self.assertIn("<ins class='l'>A\n</ins>last␍\n</code></pre>", out)


    def test_a_control_character_at_a_block_boundary_shows_in_every_view(self):
        # Sol's cycle 2 fixture: a VT and a CR before a CR LF, and a CR that ends the file.
        # The four views are drawn from the two roots: each holds its side's characters
        before, after = "Old\x0b\r\r\n\nTail\r", "New\x0b\r\r\n\nTail\r"
        out = self.drawn("edges.md", before, after)
        self.assertEqual(Roots(out).texts, {"rb": ["Old␋␍Tail␍"], "ra": ["New␋␍Tail␍"]})
        self.assertIn("<i class='rh' data-h='Before'></i><div class='ph'></div><p class='d'>Old␋␍</p><p>Tail␍</p></div>", out)
        self.assertIn("<i class='rh' data-h='After'></i><p class='n'>New␋␍</p><div class='g' data-t='Old␋␍'></div>"
                      "<p>Tail␍</p></div>", out)
        # an edited paragraph's word diff keeps them too
        out = self.drawn("edges.md", "One two old\x0b\r\r\n", "One two new\x0b\r\r\n")
        self.assertIn("<p class='x'>One two <del>old</del>␋␍</p>", out)
        self.assertIn("<p class='x'>One two <del data-t='old'></del><ins>new</ins>␋␍</p>", out)
        # the plain path: the CR of the CR LF is the line's ending, the others are shown
        self.assertIn("<code>--- before\n+++ after\n@@ -1,3 +1,3 @@\n-Old␋␍\n+New␋␍\n \n Tail␍\n"
                      "\\ No newline at end of file\n</code>", self.drawn("edges.md", before, after, 0))
        # a new file, drawn and plain
        self.assertIn("<p>New␋␍</p><p>Tail␍</p></div></div>", self.drawn("edges.md", None, after))
        self.assertIn("<code>New␋␍\n\nTail␍</code>", self.drawn("edges.md", None, after, 0))
        # as code, the changed line shows its line ending's CR too (a CR LF change shows)
        self.assertEqual(Roots(self.drawn("edges.py", before, after)).texts,
                         {"rb": ["Old␋␍␍\n\nTail␍\n"], "ra": ["New␋␍␍\n\nTail␍\n"]})

    def controlled(self, rng, kind):
        """A text with control characters at the starts and ends of its lines, inside them,
        alone on a line and at the edges of its blocks, the lines that only shape a
        Markdown file included. A line ends in LF, CR LF or CR CR LF; the last may
        end in a CR, or in nothing."""
        ctl = lambda: rng.choice(CONTROLS.replace("\t", ""))  # noqa: E731
        word = lambda: rng.choice(("alpha", "beta gamma", "x = 1", "delta é", "word"))  # noqa: E731
        shapes = (lambda: ["# " + word()], lambda: [word(), word()], lambda: ["- " + word(), "  " + word(), "1. " + word()],
                  lambda: ["> " + word(), word()], lambda: ["| a | " + word() + " |", "|---|---|", "| " + word() + " | b |"],
                  lambda: ["```py", word(), "", word(), "```"], lambda: ["---"], lambda: ["  " + word() + " \t"])
        lines = ["---", "k: " + word(), "---"] if kind == "md" and rng.random() < .3 else []
        for _ in range(rng.randint(3, 8)):
            lines += rng.choice(shapes)() if kind == "md" else [word(), "    " + word()]
            lines += [rng.choice(("", "", "", " \t", ctl(), ctl() + ctl()))]
        out = []
        for line in lines:
            if rng.random() < .25:
                line = ctl() + line
            if rng.random() < .25:
                line += ctl()
            if line and rng.random() < .15:
                at = rng.randrange(len(line))
                line = line[:at] + ctl() + line[at:]
            out.append(line + rng.choice(("\n", "\n", "\n", "\r\n", "\r\n", "\r\r\n")))
        return "".join(out) + rng.choice(("", "", "end", "end\r", "end" + ctl(), ctl()))

    def edited(self, rng, text):
        """text with some lines changed, dropped and added; its first and last lines stay."""
        lines = text.split("\n")
        for _ in range(rng.randint(1, 4)):
            at = rng.randrange(1, len(lines) - 1)
            lines[at:at + 1] = rng.choice(([], [lines[at].replace("a", "o") + " new"], [lines[at], "added " + rng.choice(CONTROLS)]))
        return "\n".join(lines)

    def shows(self, shown, texts, exact, note):
        """shown holds the picture of every control character of texts: one for each, but
        for the CR of a CR LF, which is a line's ending (exact: it is never shown)."""
        for char, picture in zip(CONTROLS, PICTURES):
            if char == "\t":
                continue
            count, most = shown.count(picture), sum(t.count(char) for t in texts)
            if char != "\r":
                self.assertEqual(count, most, (note, char))
            else:
                least = most - sum(t.count("\r\n") for t in texts)
                self.assertTrue(count == least if exact else least <= count <= most, (note, count, least, most))

    def test_no_control_character_of_a_file_goes_unshown(self):
        # generated Markdown, code and text. In the views each root shows every control
        # character of its side, wherever its line went: kept, edited, moved, deleted or
        # folded. A plain diff shows every one of the lines it holds
        from prh import diff
        raw = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
        pictures = str.maketrans(CONTROLS.replace("\t", ""), PICTURES.replace("\t", ""))
        code = lambda out: _text(re.search(r"<code>(.*)</code>", out, re.S).group(1))  # noqa: E731

        def plain(unified):
            # a CR is a line's ending before its LF, and is not before the marker's
            return re.sub(r"\r\n(?!\\ No newline at end of file\n)", "\n", unified).translate(pictures)

        rng = random.Random(56)
        kinds = {"md": 0, "py": 0, "txt": 0}
        for case in range(300):
            kind = ("md", "py", "txt")[case % 3]
            path, fn = "g." + kind, diff.diff_markdown if kind == "md" else diff.code_diff
            before = self.controlled(rng, kind)
            after = self.edited(rng, before)
            if before == after:
                continue
            kinds[kind] += 1
            note = (case, before, after)
            with Spy(float("inf")) as spy:
                out = self.drawn(path, before, after)
            self.assertIn("class='rd", out, note)
            self.assertIsNone(raw.search(out), note)
            texts = Roots(out).texts
            self.shows(texts["rb"][0], [before], False, note)
            self.shows(texts["ra"][0], [after], False, note)
            # the plain diff: of the lines as matched, when the budget runs out at the last
            # step, and with one replace when there is no budget
            matched = diff.unified(before, after, fn(before, after)["line_ops"])
            self.assertEqual(code(self.drawn(path, before, after, spy.budgets[0].spent - 1)), plain(matched), note)
            self.assertEqual(code(self.drawn(path, before, after, 0)), plain(fn(before, after, max_changed=0)["unified"]), note)
            # two files that differ from the first line to the last: the diff holds every line
            sides = ["x" + before + "y", "z" + after + "w"]
            out = self.drawn(path, sides[0], sides[1], 0)
            self.assertIsNone(raw.search(out), note)
            self.shows(code(out), sides, True, note)
            # a new file, drawn and plain
            out = self.drawn(path, None, after)
            self.assertIsNone(raw.search(out), note)
            self.shows(Roots(out).texts["ra"][0] if kind == "md" else code(out), [after], kind != "md", note)
            self.shows(code(self.drawn(path, None, after, 0)), [after], True, note)
        self.assertTrue(all(n > 90 for n in kinds.values()), kinds)


def _text(out):
    """The text a reader sees of HTML: its tags gone and its entities read, data-t included."""
    return html.unescape(re.sub(r"<[^>]*>", "", out))


class FileListTests(ReviewPageCase):
    def test_deleted_text_page_budget_caps_snapshots_in_doc_order(self):
        from prh import review

        text = "One å.\n"
        docs = [self.entry(path, text, None, status="D") for path in ("one.md", "two.md", "three.md")]
        docs.append(self.entry("new.md", None, "Added text.\n", status="A"))
        with mock.patch.object(review, "DELETED_PAGE_BYTES", 2 * len(text.encode("utf-8")), create=True):
            for _ in range(2):  # each request earns its own allowance
                page = self.page(docs)
                self.assertIn("#b:one.md", self.section(page, 1))
                self.assertIn("#b:two.md", self.section(page, 2))
                limited = self.section(page, 3)
                self.assertIn("Deleted</span>", limited)
                self.assertIn("Deleted text is hidden because the page limit was reached.", limited)
                self.assertNotIn("data-srckey", limited)
                self.assertIn("Added text.", self.section(page, 4))

    def test_deleted_text_has_one_before_root_and_is_versioned(self):
        deleted = [self.entry("gone.md", "# Gone\n\nAn **old** word.\n", None, status="D"),
                   self.entry("gone.py", "old = '<text>'\r\nreturn\x07\r", None, status="D"),
                   self.entry("long.txt", "x\n" * 20001, None, status="D")]
        page = self.page(deleted)
        markdown = self.section(page, 1)
        code = self.section(page, 2)
        self.assertIn("This file was deleted.", markdown)
        self.assertIn("<strong>old</strong>", markdown)
        self.assertIn("data-srckey='rev#b:gone.md'", markdown)
        self.assertIn("data-srckey='rev#b:gone.py'", code)
        self.assertIn("&lt;text&gt;'\nreturn␇␍", code)
        self.assertNotIn("class='rv'", markdown)
        self.assertNotIn("#a:gone", markdown + code)
        self.assertIn("20,001 lines before", self.section(page, 3))
        plan = loader.plan_for_version("rev")
        before = loader.plan_version(plan)
        self.write("before/gone.py", "different old code\n")
        self.assertNotEqual(loader.plan_version(plan), before)

    def test_new_deleted_binary_renamed_and_mode_badges(self):
        self.write("after/new.md", "# Fresh\n\nNew text.\n")
        self.write("after/new.sh", "echo <hi>\n")
        docs = [{"path": "new.md", "status": "A", "before": None, "after": "after/new.md", "added": 3, "removed": 0},
                {"path": "new.sh", "after": "after/new.sh", "before": None},
                {"path": "old.md", "status": "D", "before": "before/old.md", "after": None, "added": 0, "removed": 9},
                {"path": "logo.png", "status": "binary", "change": "M", "before": None, "after": None},
                self.entry("b/name.md", "same\n", "same\nmore\n", status="R", old="a/name.md"),
                self.entry("run.sh", "x\n", "x\n", oldMode="100644", newMode="100755")]
        page = self.page(docs)
        new = self.section(page, 1)
        self.assertIn("new.md <span class='badge badge-success'>New</span>", new)
        self.assertIn("<h3 class='md-h'>Fresh</h3>", new)
        self.assertNotIn("class='rv'", new)
        self.assertIn("<pre class='code-block' data-srckey='rev#a:new.sh' data-srclabel='new.sh'><code>echo &lt;hi&gt;\n</code></pre>",
                      self.section(page, 2))
        self.assertIn("<span class='badge badge-destructive'>Deleted</span>", self.section(page, 3))
        self.assertIn("<span class='badge badge'>Binary</span> <span class='badge'>modified</span>", self.section(page, 4))
        self.assertIn("<span class='badge badge-info'>Renamed</span> <span class='xs muted'>from a/name.md</span>",
                      self.section(page, 5))
        mode = self.section(page, 6)
        self.assertIn("<span class='badge badge-warning'>mode 100644 &rarr; 100755</span>", mode)
        self.assertIn("No change to the text.", mode)
        # every file is in the outline, and only files with text open
        self.assertEqual(re.findall(r"data-doc='doc-(\d)'", page), [str(n) for n in range(7)])
        self.assertEqual(re.findall(r"id='doc-(\d)' open", page), ["0", "1", "2", "5", "6"])

    def test_a_file_over_the_limit_falls_back_to_a_collapsed_unified_diff(self):
        before = "".join("old %d\n" % i for i in range(2600))
        after = "".join("new %d\n" % i for i in range(2600))
        for name in ("big.md", "big.py"):
            section = self.section(self.page([self.entry(name, before, after)]), 1)
            self.assertIn("<p class='alert alert-warning'>This file is shown as a plain unified diff: it has more "
                          "than 5,000 changed lines", section)
            self.assertRegex(section, r"<details class='fb'><summary>Show the unified diff</summary>"
                                      r"<pre class='code-block'[^>]*><code>--- before\n\+\+\+ after\n@@ -1,2600 \+1,2600 @@\n-old 0\n")
            self.assertNotIn("class='rv'", section)
            shutil.rmtree(self.plans)


class CostTests(ReviewPageCase):
    """What a file costs to show is bounded before the work is done: every step draws
    on the file's one budget (diff.Budget), and a file whose budget runs out at any
    step is shown plain: its unified diff, or a new file's text."""

    def test_each_block_is_parsed_once(self):
        # the engine compares a block's rendered text, and the views draw the same render
        from prh import review
        before = "Keep **this** line.\n\n| A | B |\n|---|---|\n| [x](/a) | two |\n\nSame *here*.\n"
        after = "Keep **these** lines.\n\n| A | B |\n|---|---|\n| [x](/a) | three |\n\nSame *here*.\n"
        with mock.patch.object(review, "inline_md", wraps=review.inline_md) as parse:
            review._views.__wrapped__("o.md", before, after, "rev", 1)
        texts = [c.args[0] for c in parse.call_args_list]
        self.assertEqual(sorted(texts), sorted(["Keep **this** line.", "Keep **these** lines.", "A", "B", "A", "B",
                                                "[x](/a)", "two", "[x](/a)", "three", "Same *here*.", "Same *here*."]))

    def test_a_text_over_the_cap_is_never_parsed_and_markup_is_charged_first(self):
        from prh import diff, review
        # a block over the word-diff cap is never parsed: it shows as plain text
        long = "[" * 7200 + " **old**"
        with mock.patch.object(review, "inline_md", wraps=review.inline_md) as parse:
            out = review._views.__wrapped__("b.md", long + "\n", long.replace("old", "new") + "\n", "rev", 1)
        self.assertEqual(parse.call_count, 0)
        self.assertIn(" **old**</del>", out)  # literal: a whole replace, not parsed
        self.assertNotIn("<strong>", out)
        budget = diff.Budget()
        self.assertEqual(review._md("x" * 2001, budget), "x" * 2001)
        review._md("plain words, nothing to parse", budget)
        self.assertEqual(budget.spent, 0)
        # markup is charged before it is parsed: a pass, each span, and a scan for each "["
        text = "[a](/b) [c] `d` *e* \"f\""
        self.assertEqual(len(html.escape(text)), len(text) + 10)
        review._md(text, budget)
        self.assertEqual(budget.spent, review._PARSE + (len(text) + 10) * (review._INLINE + 2 * review._OPEN)
                         + 4 * review._SPAN)
        with mock.patch.object(review, "inline_md", side_effect=AssertionError("parsed unpaid")):
            with self.assertRaises(diff.Spent):
                review._md(text, diff.Budget(budget.spent - 1))

    def test_the_cap_applies_to_each_cell_of_a_table_row(self):
        # a row of 2,401 characters in 400 short cells: every cell keeps its formatting and its word marks
        from prh import review
        row = "|" + "**a**|" * 400 + "\n"
        self.assertEqual(len(row), 2402)
        self.assertEqual(review._new.__wrapped__("t.md", row, "rev").count("<span><strong>a</strong></span>"), 400)
        head = "|" + " h |" * 400 + "\n|" + "---|" * 400 + "\n"
        out = review._views.__wrapped__("t.md", head + row, head + row[:-7] + "**b**|\n", "rev", 1)
        self.assertEqual(out.count("<span><strong><del data-t='a'></del><ins>b</ins></strong></span>"), 1)
        self.assertEqual(out.count("<span><strong>a</strong></span>"), 2 * 399)
        # a cell over the cap is literal text, and the cell beside it is not
        out = review._new.__wrapped__("t.md", "|" + "**a** " * 334 + "| **b** |\n", "rev")
        self.assertEqual((out.count("<strong>a</strong>"), out.count("**a**"), out.count("<span><strong>b</strong></span>")),
                         (0, 334, 1))

    def test_each_step_of_drawing_is_charged_its_units(self):
        from prh import diff, review
        r = review
        before = "Keep **this** line.\n\n| A | B |\n|---|---|\n| one | two |\n\nGone & lost.\n"
        after = "Keep **these** lines.\n\n| A | B |\n|---|---|\n| one | two |\n"
        with Spy() as spy:
            out = review._views.__wrapped__("s.md", before, after, "rev", 1)
        roots = re.search(r"<i class='rh' data-h='Before'></i>(.*)</div><div class='rs ra'[^>]*>"
                          r"<i class='rh' data-h='After'></i>(.*)</div></div></div>$", out, re.S).groups()
        mine = {k: spy.by[k] for k in ("_html", "_md", "_read", "_pair", "_md_rows", "_keep")}
        self.assertEqual(mine, {
            # both paragraphs, the header and the row of each side (two cells each), and the
            # deleted paragraph; a delimiter row has no text
            "_html": r._BLOCK * 7 + r._TEXT * (19 + 21 + 2 * 9 + 2 * 13 + 12) + r._CELL * 8,
            # the two paragraphs: four "*" each, and no "["
            "_md": 2 * r._PARSE + r._INLINE * (19 + 21) + r._SPAN * 8,
            # "Keep <strong>this</strong> line." (32 characters, two tags) and the after one (34),
            # each read once for the engine's words and twice for its marks; then the deleted
            # "Gone &amp; lost." (16, one entity)
            "_read": 3 * (r._MARK * 6 + r._TEXT * 32) + 3 * (r._MARK * 6 + r._TEXT * 34) + r._MARK * 5 + r._TEXT * 16,
            "_pair": r._MARK * 2 * 4,  # "Keep ", the two changed runs, "."
            "_md_rows": r._ROW * 5,
            "_keep": r._OUT * (len(roots[0]) + len(roots[1])),
        })
        self.assertEqual(spy.budgets[0].spent, sum(spy.by.values()))
        with Spy() as spy:
            out = review._views.__wrapped__("s.py", "a\nb = 1\nc\n", "a\nb = 2\nc\n", "rev", 1)
        roots = re.search(r"<i class='rh' data-h='Before'></i>(.*)</div><div class='rs ra'[^>]*>"
                          r"<i class='rh' data-h='After'></i>(.*)</div></div></div>$", out, re.S).groups()
        self.assertEqual((spy.by["_line_items"], spy.by["_keep"]),
                         (r._LINE * 6, r._OUT * (len(roots[0]) + len(roots[1]))))
        # a new Markdown file: its blocks are parsed, charged as rows and drawn on the same budget
        text = "# T\n\n| *a* | b |\n"
        with Spy() as spy:
            out = review._new.__wrapped__("n.md", text, "rev")
        inner = re.search(r"<div class='rd'><div class='rs ra'[^>]*>(.*)</div></div>$", out, re.S).group(1)
        self.assertEqual(spy.by, {
            "parse_blocks": diff._LINE * 4 + diff._CHAR * len(text) + diff._BAR * 3,
            "_new": r._ROW * 2,
            "_html": r._BLOCK * 2 + r._TEXT * (1 + 11) + r._CELL * 2,
            "_md": r._PARSE + r._INLINE * 3 + r._SPAN * 2,
            "_keep": r._OUT * len(inner)})

    def body(self, entry):
        """What the entry's section shows, drawn afresh (a drawn file is kept, whatever its budget)."""
        from prh import review
        review._views.cache_clear()
        review._new.cache_clear()
        return review.body(os.path.join(self.plans, "rev"), entry, "rev", 1)

    def test_with_no_budget_nothing_is_parsed_matched_or_drawn_as_markdown(self):
        # every kind of file, with every costly step patched to fail: the plain path calls none
        from prh import diff, markdown, review
        table = "| A | B |\n|---|---|\n| [x](/y) | `two` |\n"
        kinds = {"doc.md": ("# T\n\nThe **quick** fox.\n\n- one\n", "# T\n\nThe **slow** fox.\n\n- two\n"),
                 "table.md": (table, table.replace("two", "three")),
                 "notes.txt": ("one\ntwo\n", "one\n2\n"),
                 "code.py": ("def f():\n    return 1\n", "def f():\n    return 2\n"),
                 "data.json": ('{\n "a": 1\n}\n', '{\n "a": 2\n}\n')}
        coarse = {p: diff.code_diff(b, a, max_changed=0)["unified"] for p, (b, a) in kinds.items()}
        self.write("after/big.md", "x\n" * 20001)
        fail = lambda name: mock.Mock(side_effect=AssertionError(name + " ran with no budget"))  # noqa: E731
        patches = [mock.patch.object(markdown, "md_to_html", fail("the plan page's Markdown renderer")),
                   mock.patch.object(markdown, "inline_md", fail("inline parsing")),
                   mock.patch.object(review, "inline_md", fail("inline parsing")),
                   mock.patch.object(review, "_cells", fail("the table renderer")),
                   mock.patch.object(review, "_wrap", fail("a block's element")),
                   mock.patch.object(review, "_code_rows", fail("code rows")),
                   mock.patch.object(diff, "_word_diff", fail("a word diff")),
                   mock.patch.object(diff, "_tokens", fail("splitting into words")),
                   mock.patch.object(diff, "_frontmatter_span", fail("the block parser")),
                   mock.patch.object(diff._Matcher, "find_longest_match", fail("matching")),
                   mock.patch.object(difflib.SequenceMatcher, "find_longest_match", fail("matching")),
                   mock.patch.object(diff, "MAX_WORK", 0)]
        with Spy() as spy:
            for p in patches:
                p.start()
            try:
                for path, (before, after) in kinds.items():
                    plain = PLAIN.format(path=path, text=html.escape(coarse[path], False))
                    self.assertEqual(self.body(self.entry(path, before, after)), plain, path)
                    renamed = self.entry(path, before, after, status="R", old="old/" + path)
                    self.assertEqual(self.body(renamed), plain, path)
                    new = self.body(dict(self.entry(path, None, after), status="A"))
                    notice = PLAIN_NEW if path.endswith(".md") else ""
                    self.assertEqual(new, notice + "<pre class='code-block' data-srckey='rev#a:%s' data-srclabel='%s'>"
                                     "<code>%s</code></pre>" % (path, path, html.escape(after, False)), path)
                    deleted = self.body(dict(self.entry(path, before, None), status="D"))
                    self.assertEqual(deleted, "<p class='muted'>This file was deleted.</p>" + notice
                                     + "<pre class='code-block' data-srckey='rev#b:%s' data-srclabel='%s (before)'>"
                                     "<code>%s</code></pre>" % (path, path, html.escape(before, False)), path)
                self.assertIn("A binary file", self.body({"path": "logo.png", "status": "binary", "before": None, "after": None}))
                self.assertIn("is not valid", self.body({"path": "x.md", "status": "M", "invalid": ["after"]}))
                self.assertIn("Too large to review here: 0 lines before, 20,001 after.",
                              self.body({"path": "big.md", "status": "A", "before": None, "after": "after/big.md"}))
            finally:
                for p in reversed(patches):
                    p.stop()
        # 5 modified, 5 renamed and 4 one-sided Markdown files drew on a budget, and none spent a unit
        self.assertEqual([(b.left, b.spent) for b in spy.budgets], [(0, 0)] * 14)

    def test_nested_lists_starts_and_frontmatter_never_reach_the_plan_renderer(self):
        # a changed file's views draw each item and the frontmatter as blocks of their own (#47):
        # the plan renderer never runs, and drawing the views charges the file's budget.
        from prh import loader, markdown, pages, review
        before = "---\ntitle: \"Old\"\ntags: [a, b]\n---\n# T\n\n- one\n  - two\n    3. three\n1. x\n\n7. seven\n8. eight\n"
        after = before.replace("Old", "New").replace("two", "deux").replace("8. eight", "9. nine")
        fail = mock.Mock(side_effect=AssertionError("the plan renderer ran"))
        patches = [mock.patch.object(markdown, "md_to_html", fail), mock.patch.object(markdown, "md_file_to_html", fail),
                   mock.patch.object(loader, "md_file_to_html", fail), mock.patch.object(pages, "md_file_to_html", fail)]
        li = "<div class='li d%s' data-m='%s'>%s</div>"
        side = ("<div class='rs r{0}' data-srckey='rev#{0}:{1}' data-srclabel='{1}{2}'>")
        changed = (VIEWS.format(n=1) + "<div class='rd'>" + side.format("b", "n.md", " (before)")
                   + "<i class='rh' data-h='Before'></i><pre class='code-block x'><code><del class='l'>title: "
                   "\"<b>Old</b>\"\n</del>tags: [a, b]\n</code></pre><h3 class='md-h'>T</h3>"
                   + li % (0, "&bull;", "one") + "<div class='ph'></div>" + li % ("1 d", "&bull;", "two")
                   + li % (2, "3.", "three") + li % (0, "1.", "x") + li % (0, "7.", "seven") + "<div class='ph'></div>"
                   + li % ("0 d", "8.", "eight") + "</div>"
                   + side.format("a", "n.md", "") + "<i class='rh' data-h='After'></i>"
                   "<pre class='code-block x'><code><del class='l' data-t='title: &quot;Old&quot;'></del><ins class='l'>"
                   "title: \"<b>New</b>\"\n</ins>tags: [a, b]\n</code></pre><h3 class='md-h'>T</h3>"
                   + li % (0, "&bull;", "one") + li % ("1 n", "&bull;", "deux") + "<div class='g' data-t='two'></div>"
                   + li % (2, "3.", "three") + li % (0, "1.", "x") + li % (0, "7.", "seven")
                   + li % ("0 n", "9.", "nine") + "<div class='g' data-t='eight'></div></div></div></div>")
        new = ("<div class='rd'>" + side.format("a", "new.md", "") + "<p class='fm'>"
               "<span class='fm-k'>title:</span> <span class='fm-v fm-title'>&quot;New&quot;</span><br>\n"
               "<span class='fm-k'>tags:</span> <span class='fm-v'>[a, b]</span>\n</p><h3 class='md-h'>T</h3>"
               + li % (0, "&bull;", "one")
               + li % (1, "&bull;", "deux") + li % (2, "3.", "three") + li % (0, "1.", "x") + li % (0, "7.", "seven")
               + li % (0, "9.", "nine") + "</div></div>")
        for entry, golden, spent in ((self.entry("n.md", before, after), changed, 418542),
                                     (dict(self.entry("new.md", None, after), status="A"), new, 99264)):
            with self.subTest(path=entry["path"]), Spy() as spy:
                for p in patches:
                    p.start()
                try:
                    self.assertEqual(self.body(entry), golden)  # body() draws afresh: a cold view
                finally:
                    for p in reversed(patches):
                        p.stop()
                self.assertEqual([b.spent for b in spy.budgets], [spent])
        self.assertEqual(fail.call_count, 0)

    def boundaries(self, draw):
        """(the output, [(units spent once a step was charged, the step)]) of draw()
        with nothing to stop it."""
        from prh import diff
        marks, charge = [], diff.Budget.charge

        def charged(b, work):
            charge(b, work)
            marks.append((b.spent, sys._getframe(1).f_code.co_name))

        with mock.patch.object(diff, "MAX_WORK", float("inf")), mock.patch.object(diff.Budget, "charge", charged):
            return draw(), marks

    def test_one_unit_short_of_any_step_is_the_plain_fallback(self):
        from prh import diff, review
        before = ("---\ntitle: T\n---\n# Plan\n\nKeep **this** line & [a link](/x).\n\n- one\n- two\n\n"
                  "| A | B |\n|---|---|\n| one | two |\n\n```\nx = 1\ny = 2\n```\n\nGone.\n\nMoved words here.\n")
        after = ("---\ntitle: U\n---\n# Plan\n\nMoved words there.\n\nKeep **these** lines & [a link](/x).\n\n- two\n- one\n\n"
                 "| A | B |\n|---|---|\n| one | three |\n\n```\nx = 1\ny = 3\n```\n\nNew.\n")
        code = ("a = 1\nb = 2\nc = 3\n", "a = 1\nb = 20\nc = 3\nd = 4\n")
        cases = (("f.md", before, after, {"parse_blocks", "align", "words", "_shared", "__init__", "find_longest_match", "_ratio",
                                           "_pair_in_order", "_block_words", "_word_diff", "_hunks", "_html", "_md",
                                           "_read", "_pair", "_md_rows", "_line_items", "_keep"}),
                 ("f.py", code[0], code[1], {"_shared", "__init__", "find_longest_match", "_ratio", "_pair_in_order", "_word_diff",
                                             "_hunks", "_line_items", "_keep"}),
                 ("n.md", None, after, {"parse_blocks", "_new", "_inner", "_html", "_md", "_keep"}))
        for path, a, b, steps in cases:
            if a is None:
                draw = lambda: review._new.__wrapped__(path, b, "rev")  # noqa: E731
                plains = {PLAIN_NEW + "<pre class='code-block' data-srckey='rev#a:n.md' data-srclabel='n.md'><code>%s"
                          "</code></pre>" % html.escape(b, False)}
            else:
                draw = lambda: review._views.__wrapped__(path, a, b, "rev", 1)  # noqa: E731
                fn = diff.diff_markdown if path.endswith(".md") else diff.code_diff
                matched = diff.unified(a, b, fn(a, b)["line_ops"])
                plains = {PLAIN.format(path=path, text=html.escape(u, False))
                          for u in (matched, fn(a, b, max_changed=0)["unified"])}
                self.assertEqual(len(plains), 2)
            full, marks = self.boundaries(draw)
            self.assertEqual({step for _, step in marks}, steps, path)  # every step is on the budget
            total = marks[-1][0]
            seen = set()
            for spent, step in marks:
                with Spy(spent - 1) as spy:
                    out = draw()
                spy.check(self)
                self.assertIn(out, plains, (path, step, spent))
                self.assertTrue(spy.refused and spy.budgets[0].spent < spent, (path, step, spent))
                seen.add(out)
            self.assertEqual(seen, plains, path)  # (a modified file: of its matched lines, and before that coarse)
            with Spy(total) as spy:
                self.assertEqual(draw(), full, path)
            self.assertEqual((spy.refused, spy.budgets[0].left), ([], 0), path)

    def test_a_large_fallback_is_paid_for_out_of_the_files_budget(self):
        # a file's work and then its plain fallback stay within review._WHOLE: the
        # fallback's cost, by the bytes its text takes as HTML, is set aside first
        from prh import diff, review
        whole, plain = review._WHOLE, review._PLAIN
        self.assertEqual(review._budget("a\n", "b\n").left, diff.MAX_WORK)  # a small file's leaves it all
        self.assertEqual(review._budget("x" * 3333333).left, diff.MAX_WORK)
        self.assertEqual(review._budget("x" * 3333334).left, whole - plain * 3333334)
        for char, size in (("&", 5), ("<", 4), (">", 4), ("\0", 3), ("\r", 3), ("\x1f", 3), ("\x7f", 3), ("\t", 1),
                           ("\n", 1), ("\"", 1), ("é", 2), ("中", 3), ("😀", 4), ("\udc80", 3)):
            self.assertEqual(review._budget(char * 1000000, "y" * 2500000).left,
                             whole - plain * (size * 1000000 + 2500000), repr(char))
        self.assertEqual((review._budget("&" * 1555555).left, review._budget("&" * 1555556).left), (whole - plain * 7777775, 0))
        with mock.patch.object(diff, "MAX_WORK", 7):
            self.assertEqual(review._budget("a", "b").left, 7)  # never more than MAX_WORK
        # a file whose fallback takes it all is shown plain, and none of its lines are matched
        before = ("&" * 99 + "\n") * 16000
        after = before[:800000] + "x" + before[800001:]
        for draw, text in ((lambda: review._views.__wrapped__("big.py", before, after, "rev", 1),
                            diff.code_diff(before, after, max_changed=0)["unified"]),
                           (lambda: review._views.__wrapped__("big.md", before, after, "rev", 1),
                            diff.code_diff(before, after, max_changed=0)["unified"])):
            with Spy() as spy:
                out = draw()
            self.assertEqual(hash(out), hash(PLAIN.format(path="big.py" if "big.py" in out else "big.md",
                                                           text=html.escape(text, False))))
            self.assertEqual((spy.searches, [(b.left, b.spent) for b in spy.budgets]), ([], [(0, 0)]))
        with Spy() as spy:
            out = review._new.__wrapped__("big.md", "&" * 1555556, "rev")
        self.assertTrue(out.startswith(PLAIN_NEW + "<pre class='code-block'"), out[:200])
        self.assertEqual([(b.left, b.spent) for b in spy.budgets], [(0, 0)])
        # and a file left with part of the budget draws its views on that part
        small = "&" * 500000 + "\nold\n"
        with Spy() as spy:
            out = review._views.__wrapped__("part.py", small, small[:-4] + "new\n", "rev", 1)
        self.assertTrue(out.startswith("<div class='rv'>"), out[:200])
        self.assertEqual(spy.budgets[0].left + spy.budgets[0].spent, whole - plain * 2 * 2500005)

    def test_every_catch_of_spent_ends_in_the_whole_file_shown_plain(self):
        from prh import diff, review

        def handlers(module, caught):
            """The functions of module with an except clause for one of the names in caught."""
            return {fn.name for fn in ast.walk(ast.parse(inspect.getsource(module))) if isinstance(fn, ast.FunctionDef)
                    for h in ast.walk(fn) if isinstance(h, ast.ExceptHandler)
                    and (h.type is None or {n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "")
                                            for n in ast.walk(h.type)} & caught)}

        # Spent is caught in five places, and nothing else could swallow it: the one
        # broader clause closes a snapshot's descriptors and raises again
        self.assertEqual(handlers(diff, {"Spent"}), {"_opcodes", "code_diff", "diff_markdown"})
        self.assertEqual(handlers(review, {"Spent"}), {"_views", "_new"})
        self.assertEqual((handlers(diff, {"Exception", "BaseException"}), handlers(review, {"Exception", "BaseException"})),
                         (set(), {"_read_walk"}))
        md = ("# Plan\n\nKeep **this** line.\n\n```\nx = 1\ny = 2\n```\n",
              "# Plan\n\nKeep **these** lines.\n\n```\nx = 1\ny = 3\n```\n")
        py = ("a = 1\nb = 2\nc = 3\n", "a = 1\nb = 20\nc = 3\nd = 4\n")
        spent = mock.Mock(side_effect=diff.Spent())
        opcodes = diff._opcodes

        def coarse_from(k):
            """_opcodes, but its k-th call (from 0) and each one after can't be paid for."""
            calls = []

            def run(a, b, budget, max_changed=None):
                calls.append(1)
                if len(calls) > k:
                    return [("replace", 0, len(a), 0, len(b))], True
                return opcodes(a, b, budget, max_changed)
            return run

        # (what gives up, the file, where its Spent is caught, whether its lines were matched first)
        for name, target, attr, new, (path, a, b), matched in (
                ("matching the lines", diff, "_Matcher", spent, ("f.py",) + py, False),      # _opcodes, then code_diff
                ("matching the lines", diff, "_Matcher", spent, ("f.md",) + md, False),      # _opcodes, then diff_markdown
                ("a code file's hunks", diff, "_hunks", spent, ("f.py",) + py, True),        # code_diff
                ("parsing the blocks", diff, "parse_blocks", spent, ("f.md",) + md, True),   # diff_markdown
                ("aligning the blocks", diff, "align", spent, ("f.md",) + md, True),
                ("matching the blocks", diff, "_opcodes", coarse_from(1), ("f.md",) + md, True),  # align raises again
                ("matching a fence's lines", diff, "_opcodes", coarse_from(2), ("f.md",) + md, True),
                ("a fence's hunks", diff, "_hunks", spent, ("f.md",) + md, True),
                ("a block's word diff", diff, "_block_words", spent, ("f.md",) + md, True),
                ("a block's text as shown", review, "_seen", spent, ("f.md",) + md, True),
                ("drawing a Markdown file's rows", review, "_md_rows", spent, ("f.md",) + md, True),  # _views
                ("drawing a block", review, "_inner_pair", spent, ("f.md",) + md, True),
                ("keeping a row", review, "_keep", spent, ("f.md",) + md, True),
                ("drawing a code file's rows", review, "_code_rows", spent, ("f.py",) + py, True),
                ("keeping a code row", review, "_keep", spent, ("f.py",) + py, True)):
            fn = diff.diff_markdown if path.endswith(".md") else diff.code_diff
            unified = diff.unified(a, b, fn(a, b)["line_ops"]) if matched else fn(a, b, max_changed=0)["unified"]
            with mock.patch.object(target, attr, new):
                out = review._views.__wrapped__(path, a, b, "rev", 1)
            self.assertEqual(out, PLAIN.format(path=path, text=html.escape(unified, False)), (name, path))
        for name, target, attr in (("parsing the blocks", diff, "parse_blocks"), ("drawing a block", review, "_inner"),
                                   ("a block's element", review, "_wrap"), ("keeping a row", review, "_keep")):
            with mock.patch.object(target, attr, spent):
                out = review._new.__wrapped__("n.md", md[1], "rev")
            self.assertEqual(out, PLAIN_NEW + "<pre class='code-block' data-srckey='rev#a:n.md' data-srclabel='n.md'>"
                             "<code>%s</code></pre>" % html.escape(md[1], False), name)

    def test_a_file_over_the_size_limit_gets_a_notice(self):
        from prh import diff, review
        lines = "".join("line %d\n" % i for i in range(20001))
        big = "x" * 2000001  # one line, over the byte limit
        docs = [self.entry("lines.txt", lines.replace("line 0", "first"), lines),
                self.entry("bytes.md", big, "small\n"),
                self.entry("at-limit.txt", lines[:lines.index("line 20000")].replace("line 0", "first"),
                           lines[:lines.index("line 20000")]),
                {"path": "new.txt", "status": "A", "before": None, "after": "after/lines.txt"}]
        with mock.patch.object(diff, "diff_markdown", wraps=diff.diff_markdown) as md, \
                mock.patch.object(diff, "code_diff", wraps=diff.code_diff) as code:
            page = self.page(docs)
        self.assertIn("<p class='alert alert-warning'>Too large to review here: 20,001 lines before, 20,001 after. "
                      "Review it with git.</p>", self.section(page, 1))
        self.assertIn("Too large to review here: 1 lines before, 1 after.", self.section(page, 2))
        self.assertIn("class='rv'", self.section(page, 3))  # 20,000 lines: diffed as before
        self.assertIn("Too large to review here: 0 lines before, 20,001 after.", self.section(page, 4))
        self.assertEqual((md.call_count, code.call_count), (0, 1))  # only the file at the limit was diffed
        for n in (1, 2, 4):
            self.assertNotIn("data-srckey", self.section(page, n))  # no root, so no note can anchor there
        # a count reads no more than _COUNT_MAX and a byte, then says "more than"
        with mock.patch.object(review, "_COUNT_MAX", 3000000):
            page = self.page([self.entry("huge.txt", "ab\n" * 1000001, "ab\n" * 1000000 + "c")])
        self.assertIn("Too large to review here: more than 1,000,000 lines before, more than 1,000,000 after.", page)

    def test_a_count_that_ends_at_the_cap_is_exact(self):
        # a file of exactly _COUNT_MAX bytes is counted to its end, a last line with
        # no newline included; one byte longer and the count is "more than"
        from prh import review
        cap, half = 3000000, "a" * 1499999 + "\n"
        plan, reads = os.path.join(self.plans, "rev"), []
        real = review._take

        def take(fh):
            read = fh.read
            fh.read = lambda n=-1: reads.append(n) or read(n)  # noqa: E731
            return real(fh)

        with mock.patch.object(review, "_COUNT_MAX", cap), mock.patch.object(review, "_take", take):
            for text, count in ((half + half, (2, False)), (half + "b" * 1500000, (2, False)),
                                (half + half + "c", (2, True)), (half + "b" * 1500001, (1, True)),
                                ("ab\n" * 1000000, (1000000, False)), ("a" * cap, (1, False)),
                                ("a" * (cap + 1), (0, True))):
                del reads[:]
                self.write("after/cap.txt", text)
                self.assertEqual(review._load(plan, "after/cap.txt"), count, (len(text), text[-2:]))
                self.assertTrue(all(0 < n <= 1 << 20 for n in reads) and sum(reads) == cap + 1, reads)
            self.write("before/cap.txt", half + half)
            self.write("after/cap.txt", half + "b" * 1500000)
            page = self.page([{"path": "cap.txt", "before": "before/cap.txt", "after": "after/cap.txt"}])
        self.assertIn("Too large to review here: 2 lines before, 2 after.", page)

    def test_a_large_snapshot_is_not_read_whole(self):
        # over MAX_BYTES, a snapshot is read in chunks for its count, never at once
        from prh import review
        self.write("after/big.txt", "a\n" * 1100000)
        reads = []
        real = review._take

        def take(fh):
            read = fh.read
            fh.read = lambda n=-1: reads.append(n) or read(n)  # noqa: E731
            return real(fh)

        with mock.patch.object(review, "_take", take):
            self.assertEqual(review._load(os.path.join(self.plans, "rev"), "after/big.txt"), (1100000, False))
        self.assertTrue(reads and all(0 < n <= 1 << 20 for n in reads), reads)


def generated(scale):
    """(label, path, before, after) of generated files of each kind of content, about
    scale * 40 lines each: the after text, and a before text with lines edited, dropped
    and moved."""
    rng = random.Random(11)
    words = "the a of to and in plan hub page server note save branch change test budget render".split()
    sent = lambda n: " ".join(rng.choice(words) for _ in range(n))  # noqa: E731
    n = 40 * scale
    texts = {
        "prose.md": "".join(sent(12) + "\n" + ("\n" if i % 4 == 3 else "") for i in range(n)),
        "markup.md": "".join("%s [%s](/%d) `%s` *%s* **%s** [[ `` ** [x](javascript:y) ![i](/p.png)\n\n"
                             % (sent(3), sent(1), i, sent(1), sent(1), sent(2)) for i in range(n // 2)),
        "wide-table.md": "".join("|" + "|".join("c%d" % (i * 50 + j) for j in range(25 * scale)) + "|\n"
                                 + ("|-" * (25 * scale) + "|\n" if not i else "") for i in range(8)),
        "tall-table.md": "| a | b |\n|---|---|\n" + "".join("| %s | %s |\n" % (sent(2), sent(3)) for _ in range(n)),
        "long-lines.md": "".join(("x" * 1990 + " " + sent(1))[:1999] + "\n\n" for _ in range(scale)) + sent(900) + "\n",
        "crlf.md": "".join(sent(8) + "\r\n" + ("\r\n" if i % 3 == 2 else "") for i in range(n)),
        "nested.md": "".join("%s%s %s\n" % ("  " * (i % 4), "%d." % i if i % 3 else "-", sent(4))
                             + ("> %s\n> %s\n\n" % (sent(3), sent(2)) if i % 7 == 6 else "") for i in range(n)),
        "fence.md": "# T\n\n```py\n" + "".join("%s = %d\n" % (rng.choice(words), i) for i in range(n)) + "```\n",
        "code.py": "".join("    %s = %s(%d)  # <&>\n" % (rng.choice(words), rng.choice(words), i) for i in range(n)),
        "data.json": json.dumps({"k%d" % i: [sent(2), i] for i in range(n // 4)}, indent=1) + "\n",
        "notes.txt": "".join(sent(6) + "\n" for _ in range(n)),
    }
    for path, after in texts.items():
        lines = after.split("\n")
        for k in range(3, len(lines), 9):  # edit a word of every ninth line
            lines[k] = lines[k].replace(" ", " old ", 1) if " " in lines[k] else lines[k] + "x"
        del lines[len(lines) // 3:len(lines) // 3 + 2]  # two lines dropped
        lines[4:4] = [lines.pop() for _ in range(min(3, len(lines) - 5))][::-1]  # the last lines, moved up
        yield path, "\n".join(lines) + ("" if path == "notes.txt" else "\n"), after


class GeneratedFileTests(ReviewPageCase):
    """Generated files of every kind (modified, added, deleted, renamed) and content:
    whatever the budget, a file spends no more than it, and shows either exactly what
    it shows with no limit or the plain fallback. Counts only: bench_hub.py times."""

    def draw(self, entry, units=None):
        """(the section's body, the budgets made) for the entry, on a budget of units."""
        from prh import review
        review._views.cache_clear()
        review._new.cache_clear()
        with Spy(units) as spy:
            out = review.body(os.path.join(self.plans, "rev"), entry, "rev", 1)
        spy.check(self)
        self.assertLessEqual(len(spy.budgets), 1)
        return out, spy.budgets

    def plain(self, entry, text, out):
        """The diff text that out, a modified file's plain fallback, shows (True for a
        new file's plain text), or None when out is anything else."""
        from prh import review
        path = entry["path"]
        if entry["status"] in ("A", "D"):
            deleted = entry["status"] == "D"
            notice = "<p class='muted'>This file was deleted.</p>" if deleted else ""
            notice += PLAIN_NEW if path.endswith(".md") else ""
            side, suffix = ("b", " (before)") if deleted else ("a", "")
            return out == notice + (f"<pre class='code-block' data-srckey='rev#{side}:{path}' "
                                    f"data-srclabel='{path}{suffix}'><code>"
                                    f"{html.escape(review._shown(text), False)}</code></pre>") or None
        m = re.fullmatch(re.escape(PLAIN).replace(r"\{path\}", re.escape(path)).replace(r"\{text\}", "([^<]*)"), out, re.S)
        return m and html.unescape(m.group(1))

    def test_any_budget_gives_the_views_or_the_plain_fallback(self):
        from prh import diff, review
        for path, before, after in generated(2):
            entries = [self.entry(path, before, after), self.entry(path, before, after, status="R", old="old/" + path),
                       dict(self.entry(path, None, after), status="A"), dict(self.entry(path, before, None), status="D")]
            for entry in entries:
                full, budgets = self.draw(entry, float("inf"))
                status = entry["status"]
                if status in ("A", "D") and not path.endswith(".md"):
                    self.assertEqual(budgets, [], path)  # nothing to pay for: a line, or plain text
                    continue
                total = budgets[0].spent
                self.assertEqual(self.draw(entry, float("inf"))[1][0].spent, total)  # the same count each time
                if status in ("M", "R"):  # the diff fallback may show matched or coarse lines
                    fn = diff.diff_markdown if path.endswith(".md") else diff.code_diff
                    with mock.patch.object(diff, "MAX_WORK", float("inf")):
                        plains = [review._shown(u) for u in (diff.unified(before, after, fn(before, after)["line_ops"]),
                                                             fn(before, after, max_changed=0)["unified"])]
                side = "b" if status == "D" else "a"
                self.assertTrue(f"class='rs r{side}'" in full and total > 0, path)
                for units in (0, 1, total // 9, total // 2, total - 1, total, 2 * total):
                    out, budgets = self.draw(entry, units)
                    self.assertLessEqual(budgets[0].spent, units, (path, entry["status"], units))
                    if units >= total:
                        self.assertEqual((out, budgets[0].spent), (full, total), (path, entry["status"], units))
                    else:
                        shown = self.plain(entry, before if status == "D" else after, out)
                        self.assertTrue(shown, (path, entry["status"], units, out[:300]))
                        self.assertTrue(shown is True or shown in plains, (path, entry["status"], units))

    def test_files_near_the_limits_spend_no_more_than_the_budget(self):
        # the default budget, on files near the size limit and the inputs Sol's reviews found
        from prh import diff
        rng = random.Random(5)
        words = "the a of to and in plan hub page server note save".split()
        sent = lambda n: " ".join(rng.choice(words) for _ in range(n))  # noqa: E731
        wide = "|h" * 1000 + "|\n" + "|-" * 1000 + "|\n" + "".join(
            "|" + "|".join(str((i * 7 + j) % 1000) for j in range(1000)) + "|\n" for i in range(400))
        bullets = "".join("- %s\n" % sent(8) for _ in range(19990))
        blocks = "".join("`*[a](" * 333 + "\n\n" for _ in range(900))
        prose = "".join(sent(12) + "\n" for _ in range(19999))
        cases = (("a 400 x 1,000 table, one cell changed", "t.md", wide.replace("|500|", "|x|", 1), wide, "plain"),
                 ("a 400 x 1,000 table, added", "t.md", None, wide, "plain"),
                 ("19,990 bullets, one changed", "b.md", bullets.replace("- ", "- changed ", 1), bullets, "plain"),
                 ("12,000 bullets, added", "b.md", None, bullets[:bullets.index("\n", 400000) + 1], "views"),
                 ("900 blocks of 1,998 characters of markup, added", "m.md", None, blocks, "plain"),
                 ("900 blocks of 1,998 characters of markup, one changed", "m.md", blocks.replace("a", "b", 1), blocks, "plain"),
                 ("three paragraphs of 7,200 [, added", "k.md", None, ("[" * 7200 + "\n\n") * 3, "views"),
                 ("19,999 lines of prose in a text file, one changed", "p.txt", prose.replace(" ", " x ", 1), prose, "views"),
                 ("19,999 lines of prose, every third edited", "p.md",
                  "".join(l + " x\n" if i % 3 == 0 else l + "\n" for i, l in enumerate(prose.split("\n")[:-1])), prose, "plain"),
                 ("a line of 2,000,000 bytes, its end changed", "l.md", "x" * 1999990 + " old\n", "x" * 1999990 + " new\n", "plain"))
        for label, path, before, after, shows in cases:
            entry = dict(self.entry(path, before, after), status="M" if before is not None else "A")
            out, budgets = self.draw(entry)
            self.assertEqual(len(budgets), 1, label)  # (not over the size limit: it is drawn)
            self.assertLessEqual(budgets[0].spent, diff.MAX_WORK, label)
            if shows == "views":
                self.assertTrue("class='rs ra'" in out, label)
            else:
                shown = self.plain(entry, after, out)
                self.assertTrue(shown, (label, out[:200]))
                if shown is not True:
                    check_unified(self, shown, before, after)
            shutil.rmtree(self.plans)


class ContainmentTests(ReviewPageCase):
    def test_a_snapshot_must_stay_inside_the_plan_folder(self):
        outside = os.path.join(self.root, "secret.md")
        with open(outside, "w") as f:
            f.write("TOP SECRET\n")
        self.write("after/ok.md", "fine\n")
        self.write("before/ok.md", "fine before\n")
        os.makedirs(os.path.join(self.plans, "rev", "links"), exist_ok=True)
        os.symlink(outside, os.path.join(self.plans, "rev", "links", "file.md"))
        os.symlink(self.root, os.path.join(self.plans, "rev", "links", "dir"))
        escapes = ["../../secret.md", outside, "links/file.md", "links/dir/secret.md", "before/../../../secret.md"]
        docs = [{"path": "e%d.md" % i, "before": rel, "after": "after/ok.md"} for i, rel in enumerate(escapes)]
        docs += [{"path": "f%d.md" % i, "before": "before/ok.md", "after": rel} for i, rel in enumerate(escapes)]
        docs.append({"path": "inside.md", "before": "after/../before/ok.md", "after": "after/ok.md"})
        page = self.page(docs)
        self.assertNotIn("SECRET", page)
        for n in range(1, len(escapes) * 2 + 1):
            self.assertIn("snapshot is missing, is not UTF-8 text, or is outside the plan folder", self.section(page, n))
        inside = self.section(page, len(escapes) * 2 + 1)
        self.assertIn("<p class='x'>fine<del> before</del></p>", inside)
        self.assertIn("<p class='x'>fine<del data-t=' before'></del></p>", inside)

    def links(self):
        """A secret outside the plan folder, files inside it, and links to both at
        each level of a snapshot path: the rel paths that reach a file through a link."""
        outside = os.path.join(self.root, "secret.md")
        with open(outside, "w") as f:
            f.write("TOP SECRET\n")
        self.write("before/ok.md", "fine before\n")
        self.write("after/ok.md", "fine\n")
        self.write("after/deep/ok.md", "fine\n")
        plan = os.path.join(self.plans, "rev")
        os.symlink(os.path.join(plan, "after", "ok.md"), os.path.join(plan, "after", "in-file.md"))  # inside, still a link
        os.symlink(os.path.join(plan, "after", "deep"), os.path.join(plan, "after", "in-dir"))
        os.symlink(os.path.join(plan, "after"), os.path.join(plan, "top"))
        os.symlink(outside, os.path.join(plan, "after", "deep", "out-file.md"))
        os.symlink(self.root, os.path.join(plan, "after", "deep", "out-dir"))
        return ["after/in-file.md", "after/in-dir/ok.md", "top/ok.md", "top/deep/ok.md",
                "after/deep/out-file.md", "after/deep/out-dir/secret.md"]

    def refused(self, rels, read=None):
        """Each rel as an after snapshot is not shown, and nothing outside leaks."""
        from prh import review
        for rel in rels:
            self.assertIsNone(review.snapshot(os.path.join(self.plans, "rev"), rel), rel)
        page = self.page([{"path": "f%d.md" % i, "before": "before/ok.md", "after": rel} for i, rel in enumerate(rels)])
        self.assertNotIn("SECRET", page)
        for n in range(1, len(rels) + 1):
            self.assertIn(review.MISSING, self.section(page, n), rels[n - 1])

    def test_a_link_at_any_level_of_a_snapshot_path_is_refused(self):
        rels = self.links()
        self.refused(rels)
        from prh import review
        self.assertTrue(review._WALK)  # this platform walks with dir_fd and O_NOFOLLOW
        self.assertEqual(review.snapshot(os.path.join(self.plans, "rev"), "after/deep/ok.md"), "fine\n")

    def test_without_dir_fd_each_part_is_checked(self):
        from prh import review
        rels = self.links()
        plan = os.path.join(self.plans, "rev")
        with mock.patch.object(review, "_WALK", False):
            self.refused(rels)
            self.assertEqual(review.snapshot(plan, "after/deep/ok.md"), "fine\n")
            # a link the check does not see as one still can't lead out of the plan folder
            unseen = types.SimpleNamespace(S_ISLNK=lambda mode: False, S_ISREG=stat.S_ISREG)
            with mock.patch.object(review, "stat", unseen):
                self.assertEqual(review.snapshot(plan, "after/in-dir/ok.md"), "fine\n")
                self.assertIsNone(review.snapshot(plan, "after/deep/out-dir/secret.md"))

    def test_an_openspec_snapshot_is_read_with_and_without_dir_fd(self):
        # an OpenSpec change is listed from openspec/changes, not plansDir: its
        # snapshots are checked against the change folder, in both readers
        from prh import review
        changes = os.path.join(self.root, "openspec", "changes")
        change = os.path.join(changes, "rev")
        for rel, text in (("before/a.md", "x\n"), ("after/a.md", "y\n"), ("after/deep/ok.md", "fine\n"),
                          ("summary.md", "# Review summary\n")):
            os.makedirs(os.path.dirname(os.path.join(change, rel)), exist_ok=True)
            with open(os.path.join(change, rel), "w") as f:
                f.write(text)
        with open(os.path.join(change, "plan.json"), "w") as f:
            json.dump({"kind": "review", "title": "Review: t3/x",
                       "docs": ["summary.md", {"path": "a.md", "before": "before/a.md", "after": "after/a.md"}]}, f)
        os.makedirs(self.plans)  # plansDir is another folder
        with open(os.path.join(self.root, "secret.md"), "w") as f:
            f.write("SECRET\n")
        os.symlink(os.path.join(self.root, "secret.md"), os.path.join(change, "after", "out.md"))
        os.symlink(os.path.join(change, "after", "deep"), os.path.join(change, "after", "in-dir"))
        os.symlink(change, os.path.join(changes, "linked"))
        with mock.patch.object(loader, "REPO", self.root), mock.patch.dict(loader.CFG, source="openspec"):
            plans = loader._load_openspec(changes)
            plan = [p for p in plans if p["id"] == "rev"][0]
            for walk in (True, False):
                with mock.patch.object(review, "_WALK", walk):
                    self.assertEqual(review.snapshot(change, "after/a.md"), "y\n", walk)
                    self.assertEqual(review.snapshot(change, "after/deep/ok.md"), "fine\n", walk)
                    review._views.cache_clear()
                    section = self.section(pages.render_plan(plan, plans, ""), 1)
                    self.assertIn("class='rv'", section, walk)
                    self.assertNotIn(review.MISSING, section, walk)
                    # a link in the change, and a change folder that is a link, are still refused
                    for pdir, rel in ((change, "after/out.md"), (change, "after/in-dir/ok.md"),
                                      (os.path.join(changes, "linked"), "after/a.md")):
                        self.assertIsNone(review.snapshot(pdir, rel), (walk, rel))

    def test_a_link_swapped_in_before_any_open_is_not_followed(self):
        # the walk has no separate check: each part, the plan folder's own included, is
        # opened from the trusted listing folder without following a link, so a part
        # swapped for a link just before its open is refused
        from prh import review
        real_open = os.open
        for name, rel in (("rev", "rev"), ("deep", "rev/after/deep"), ("ok.md", "rev/after/deep/ok.md")):
            with self.subTest(swapped=name):
                shutil.rmtree(self.plans, True)
                shutil.rmtree(os.path.join(self.root, "decoy"), True)
                self.write("after/deep/ok.md", "fine\n")
                decoy = os.path.join(self.root, "decoy", rel)
                os.makedirs(os.path.dirname(os.path.join(self.root, "decoy", "rev/after/deep/ok.md")))
                with open(os.path.join(self.root, "decoy", "rev/after/deep/ok.md"), "w") as f:
                    f.write("SECRET\n")
                swapped = []

                def swap_then_open(path, flags, *a, **kw):
                    if path == name and kw.get("dir_fd") is not None and not swapped:
                        real = os.path.join(self.plans, rel)
                        os.rename(real, real + ".was")
                        os.symlink(decoy, real)
                        swapped.append(path)
                    return real_open(path, flags, *a, **kw)

                with mock.patch.object(os, "open", swap_then_open):
                    self.assertIsNone(review.snapshot(os.path.join(self.plans, "rev"), "after/deep/ok.md"))
                self.assertEqual(swapped, [name])

    def test_a_plan_folder_that_is_a_link_shows_no_snapshot(self):
        # the loader lists it (it resolves inside the plans folder); its page renders,
        # and its files say their snapshots can't be shown
        from prh import review
        self.entry("a.md", "x\n", "y\n")
        self.write("summary.md", "# Review summary\n")
        self.write("plan.json", json.dumps({"id": "rev", "kind": "review", "title": "Review: t3/x",
                                            "docs": ["summary.md", {"path": "a.md", "before": "before/a.md",
                                                                    "after": "after/a.md"}]}))
        os.makedirs(os.path.join(self.plans, "store"))
        os.rename(os.path.join(self.plans, "rev"), os.path.join(self.plans, "store", "rev"))
        os.symlink(os.path.join(self.plans, "store", "rev"), os.path.join(self.plans, "rev"))
        plans = loader._load_generic(self.plans)
        self.assertEqual([p["id"] for p in plans], ["rev"])
        for walk in (True, False):
            with mock.patch.object(review, "_WALK", walk):
                page = pages.render_plan(plans[0], plans, "")
                self.assertIn(review.MISSING, self.section(page, 1))
                self.assertIsNone(review.snapshot(os.path.join(self.plans, "rev"), "after/a.md"))
        # the same folder, not linked, shows its views
        os.unlink(os.path.join(self.plans, "rev"))
        os.rename(os.path.join(self.plans, "store", "rev"), os.path.join(self.plans, "rev"))
        self.assertEqual(review.snapshot(os.path.join(self.plans, "rev"), "after/a.md"), "y\n")

    @unittest.skipUnless(os.path.isdir("/dev/fd"), "needs /dev/fd")
    def test_a_folder_or_fifo_as_the_last_part_leaks_no_descriptor(self):
        from prh import review
        self.write("after/sub/x.md", "x\n")
        if hasattr(os, "mkfifo"):
            os.mkfifo(os.path.join(self.plans, "rev", "after", "pipe"))
        plan = os.path.join(self.plans, "rev")
        for walk in (True, False):
            with mock.patch.object(review, "_WALK", walk):
                review.snapshot(plan, "after/sub")  # anything opened once, for a fair count
                before = len(os.listdir("/dev/fd"))
                for _ in range(10):
                    self.assertIsNone(review.snapshot(plan, "after/sub"))
                    self.assertIsNone(review.snapshot(plan, "after/pipe"))
                self.assertEqual(len(os.listdir("/dev/fd")), before, "walk" if walk else "checked")
        # wrapping the descriptor can fail too: it is still closed
        with mock.patch("builtins.open", side_effect=OSError("no wrap")):
            before = len(os.listdir("/dev/fd"))
            self.assertIsNone(review.snapshot(plan, "after/sub/x.md"))
            self.assertEqual(len(os.listdir("/dev/fd")), before)

    def test_without_dir_fd_a_file_swapped_after_its_check_is_refused(self):
        # what the check saw must be the file opened: the same device and inode
        from prh import review
        plan = os.path.join(self.plans, "rev")
        self.links()
        real_lstat, swapped = os.lstat, []

        def lstat_then_swap(path, *a, **kw):
            st = real_lstat(path, *a, **kw)
            if path.endswith(os.path.join("deep", "ok.md")) and not swapped:
                os.replace(os.path.join(self.root, "secret.md"), path)
                swapped.append(path)
            return st

        with mock.patch.object(review, "_WALK", False), mock.patch.object(os, "lstat", lstat_then_swap):
            self.assertIsNone(review.snapshot(plan, "after/deep/ok.md"))
        self.assertEqual(len(swapped), 1)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_a_fifo_is_refused_without_blocking(self):
        from prh import review
        self.write("before/ok.md", "fine before\n")
        os.makedirs(os.path.join(self.plans, "rev", "after"), exist_ok=True)
        os.mkfifo(os.path.join(self.plans, "rev", "after", "pipe.md"))
        for walk in (True, False):
            with mock.patch.object(review, "_WALK", walk):
                self.refused(["after/pipe.md"])

    def test_snapshot_paths_are_normalised_and_must_stay_below_the_folder(self):
        from prh import review
        plan = os.path.join(self.plans, "rev")
        self.write("before/ok.md", "fine before\n")
        self.write("after/ok.md", "fine\n")
        for walk in (True, False):
            with mock.patch.object(review, "_WALK", walk):
                for rel in ("after/../before/ok.md", "after/x/../ok.md", "./after//ok.md", "after/./ok.md"):
                    self.assertIsNotNone(review.snapshot(plan, rel), rel)
                # absolute (inside or outside the plan), empty, the folder itself, or above it
                for rel in (os.path.join(plan, "after", "ok.md"), os.path.join(self.root, "secret.md"), "", ".",
                            "after/..", "..", "../rev/after/ok.md", "after/../../rev/after/ok.md", "after/ok.md\0",
                            "after/\udc80.md", "after/\ud800.md", 5, None, "after"):
                    self.assertIsNone(review.snapshot(plan, rel), rel)

    def test_an_entry_that_is_not_a_file_entry_is_skipped(self):
        page = self.page([{"path": ""}, {"before": "a"}, {"path": 5}, ["x"], {"path": "ok.md", "status": "D"}])
        self.assertEqual(re.findall(r"id='doc-(\d)'", page), ["0", "1"])


class EscapingTests(ReviewPageCase):
    def test_every_field_is_html_text(self):
        evil = "<img src=x onerror=alert(1)>'\"&"
        e = self.entry("a%s.md" % evil, "| %s |\n\nKeep '%s' here.\n" % (evil, evil), "| cell |\n\nKeep here.\n",
                       status="R", old="o%s.md" % evil, oldMode=evil, newMode="100644", added=3, removed=1)
        page = self.page([e, dict(e, path="b%s.md" % evil, added=evil)])
        self.assertNotIn("<img", page)
        self.assertNotIn("onerror=alert(1)>", page)
        shown = "&lt;img\\x20src=x\\x20onerror=alert(1)&gt;&#x27;\\&quot;&amp;"  # as label() writes it
        self.assertIn("<summary>a%s.md <span class='badge badge-info'>Renamed</span>" % shown, page)
        self.assertIn("from o%s.md" % shown, page)
        self.assertIn("mode %s &rarr; 100644" % shown, page)
        self.assertIn("data-t='&lt;img src=x onerror=alert(1)&gt;&#x27;&quot;&amp;'", page)
        # a count that is not a number makes the entry invalid; its path is still text
        self.assertIn("<summary>b%s.md <span class='badge badge-destructive'>Invalid</span>" % shown, page)

    def test_a_raw_svg_figure_in_a_changed_file_stays_text(self):
        # the plan pages draw a raw <figure><svg> line as a diagram; a reviewed file's views never do
        figure = ('<figure><svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
                  "<figcaption>cap</figcaption></figure>")
        page = self.page([self.entry("fig.md", "# T\n\nOld.\n", "# T\n\n%s\n\nNew.\n" % figure),
                          dict(self.entry("new.md", None, "%s\n\n```diff\n+%s\n```\n" % (figure, figure)), status="A"),
                          self.entry("fig.html", "<p>x</p>\n", figure + "\n")])
        for n in (1, 2, 3):  # each file's section; the page's own icons are SVG
            section = self.section(page, n)
            for tag in ("<svg", "<figure", "<rect", "<figcaption"):
                self.assertNotIn(tag, section, n)
            self.assertIn("&lt;figure&gt;&lt;svg", section, n)


class LabelTests(ReviewPageCase):
    def labels(self, page):
        """Each changed file's (summary, outline link, tick aria-label, tick value)."""
        sums = re.findall(r"<details class='spec-section card rf' id='doc-(\d+)'[^>]*><summary>(.*?) <span", page)
        out = []
        for n, summary in sums:
            m = re.search(r"<input type='checkbox' value='([^']*)' data-doc='doc-%s' aria-label='(.*?) read'>"
                          r"</label><a href='#doc-%s'>(.*?)</a>" % (n, n), page)
            out.append((html.unescape(summary), html.unescape(m.group(3)), html.unescape(m.group(2)), html.unescape(m.group(1))))
        return out

    def test_file_labels_escape_names_as_the_generator_does(self):
        from prh.names import label
        names = [" lead.md", "trail.md ", "two  spaces.md", "zero\u200bwidth.md", "rtl\u200f.md", "plain.md",
                 "caf\u00e9.md"]
        page = self.page([{"path": p, "status": "D", "before": None, "after": None} for p in names])
        shown = ["\\x20lead.md", "trail.md\\x20", "two\\x20\\x20spaces.md", "zero\\u200bwidth.md",
                 "rtl\\u200f.md", "plain.md", "caf\\xe9.md"]
        self.assertEqual([label(p) for p in names], shown)
        self.assertEqual([lab[:3] for lab in self.labels(page)], [(s, s, s) for s in shown])
        self.assertEqual(len({s for s in shown}), len(names))  # no two names look the same

    def test_a_label_is_on_each_root_and_the_rename_badge(self):
        page = self.page([self.entry("a  b.md", "x\n", "y\n", status="R", old=" old.md")])
        self.assertIn("data-srclabel='a\\x20\\x20b.md (before)'", page)
        self.assertIn("data-srclabel='a\\x20\\x20b.md'", page)
        self.assertIn("from \\x20old.md", page)

    def test_read_ticks_never_share_a_value(self):
        # a changed summary.md at the root of the repository, next to the generated one
        page = self.page([self.entry("summary.md", "x\n", "y\n"), self.entry("a b.md", "x\n", "y\n")])
        ticks = re.findall(r"<input type='checkbox' value='([^']*)' data-doc", page)
        self.assertEqual(ticks, ["summary.md", "#f:summary.md", "#f:a%20b.md"])


class MalformedEntryTests(ReviewPageCase):
    def test_an_entry_with_a_wrong_type_shows_as_invalid(self):
        bad = [{"path": "change.md", "status": "binary", "change": []}, {"path": "status.md", "status": 5},
               {"path": "before.md", "before": 3, "after": "after/x.md"}, {"path": "added.md", "added": -1},
               {"path": "removed.md", "removed": True}, {"path": "mode.md", "oldMode": 100644},
               {"path": "old.md", "status": "R", "old": ["x"]}, {"path": "gen.md", "generated": "yes"},
               {"path": "kind.md", "status": "X"}]
        page = self.page(bad + [self.entry("ok.md", "x\n", "y\n", generated=True, oldMode=None, added=None)])
        for n, (entry, field) in enumerate(zip(bad, ["change", "status", "before", "added", "removed", "oldMode", "old",
                                                       "generated", "status"]), 1):
            section = self.section(page, n)
            self.assertIn("<summary>%s <span class='badge badge-destructive'>Invalid</span></summary>" % entry["path"], section)
            self.assertIn("This entry in plan.json is not valid (%s has the wrong type or value)" % field, section)
        self.assertIn("class='rv'", self.section(page, len(bad) + 1))

    def test_a_lone_surrogate_path_renders(self):
        # JSON may hold a lone surrogate: the label escapes it, the key holds its bytes
        page = self.page([self.entry("ok.md", "x\n", "y\n"), {"path": "x\ud800.md", "status": "binary",
                                                                "change": "D"}])
        page.encode("utf-8")  # the page can be sent
        self.assertIn("<summary>x\\ud800.md <span class='badge badge'>Binary</span>", page)
        self.assertIn("value='#f:x%ED%A0%80.md'", page)
        from prh import review
        self.assertIn("data-srckey='rev#a:x%ED%A0%80.md'", review.root("rev", "a", "x\ud800.md"))


class PageTests(ReviewPageCase):
    def test_review_assets_load_on_review_pages_only(self):
        review = self.page([self.entry("a.md", "x\n", "y\n")])
        plain = self.page([], kind=None, plan="plain")
        for page, has in ((review, True), (plain, False)):
            self.assertEqual(bool(re.search(r'<link rel="stylesheet" href="/assets/review\.css\?v=\w{8}">', page)), has)
            self.assertEqual(bool(re.search(r'<script src="/assets/review\.js\?v=\w{8}" defer></script>', page)), has)

    def test_a_review_takes_pull_request_verdicts(self):
        review = self.page([])
        plain = self.page([], kind=None, plan="plain")
        labels = lambda page: re.findall(r"<input type='radio' name='verdict' value='(\w+)' >\s*<span>([^<]+)<small>", page)
        self.assertEqual(labels(review), [("approve", "Approve"), ("approve_with_changes", "Approve with changes"),
                                          ("hold", "Request changes"), ("reject", "Close")])
        self.assertEqual(labels(plain), [("approve", "Approve"), ("approve_with_changes", "Approve with changes"),
                                         ("hold", "Hold"), ("reject", "Reject")])

    def test_object_docs_of_a_plan_that_is_not_a_review_stay_hidden(self):
        page = self.page([self.entry("a.md", "x\n", "y\n")], kind=None)
        self.assertNotIn("class='rv'", page)
        self.assertNotIn("review.css", page)


class NoteRootTests(ReviewPageCase):
    def roots(self, page, path):
        """{side: (srckey, srclabel, text)} of path's roots."""
        out, quoted = {}, re.escape(html.escape(path))
        for side in ("rb", "ra"):
            m = re.search(r"<div class='rs %s' data-srckey='([^']*)' data-srclabel='([^']*)'>" % side, page)
            out[side] = m and (html.unescape(m.group(1)), html.unescape(m.group(2)))
        texts = Roots(page).texts
        return {side: out[side] + (texts[side][0],) for side in out if out[side]}

    def test_each_side_is_a_root_keyed_by_page_side_and_path(self):
        page = self.page([self.entry("docs/a b#c.md", "Old words.\n", "New words.\n")])
        roots = self.roots(page, "docs/a b#c.md")
        self.assertEqual(roots["rb"], ("rev#b:docs/a%20b%23c.md", "docs/a\\x20b#c.md (before)", "Old words."))
        self.assertEqual(roots["ra"], ("rev#a:docs/a%20b%23c.md", "docs/a\\x20b#c.md", "New words."))

    def test_a_files_roots_do_not_depend_on_other_files(self):
        alone = self.page([self.entry("b.md", "- x\n- y\n", "- y\n- x\n- z\n")])
        shutil.rmtree(self.plans)
        crowded = self.page([self.entry("a.md", "one\n", "two\n"), self.entry("b.md", "- x\n- y\n", "- y\n- x\n- z\n")])
        b = lambda page: re.search(r"(<div class='rd'><div class='rs rb' data-srckey='rev#b:b\.md'.*?)</details>", page, re.S).group(1)
        self.assertEqual(re.sub(r"\bv\d", "v", b(alone)), re.sub(r"\bv\d", "v", b(crowded)))

    def test_new_files_and_fallbacks_are_roots_too(self):
        self.write("after/new.md", "# Fresh\n")
        big = self.entry("big.txt", "".join("a%d\n" % i for i in range(2600)), "".join("b%d\n" % i for i in range(2600)))
        page = self.page([{"path": "new.md", "before": None, "after": "after/new.md"}, big])
        self.assertIn("<div class='rd'><div class='rs ra' data-srckey='rev#a:new.md' data-srclabel='new.md'>", page)
        self.assertIn("<pre class='code-block' data-srckey='rev#u:big.txt' data-srclabel='big.txt (diff)'>", page)


class NoteOwnershipTests(ReviewPageCase):
    """A review page's notes carry their root's key, "<page>#<side>:<path>": the page
    owns them, and no other page does."""

    def note(self, srckey):
        return {"id": "fb_" + srckey.replace("#", "-"), "kind": "selection", "srckey": srckey,
                "selection": "words", "text": "a note", "gstart": 0, "gend": 5}

    def test_a_page_saves_and_lists_notes_on_its_own_roots(self):
        for page in ("rev", "sub/rev"):
            saved = state.append_annotation(page, self.note(page + "#a:x.md"))
            self.assertIsNotNone(saved, page)
            self.assertEqual([n["srckey"] for n in state.load_annotations(page)], [page + "#a:x.md"])
            self.assertEqual(state.remove_annotation(page, saved["id"]), 1)
            cut = state._append_removed_event(page, {"op": "add", "id": "r_1", "srckey": page + "#b:x.md",
                                                     "text": "gone words", "gstart": 0, "gend": 4})
            self.assertIsNotNone(cut, page)
            self.assertEqual([c["srckey"] for c in state.load_removed(page)], [page + "#b:x.md"])

    def test_a_page_refuses_another_pages_roots(self):
        # only "#a:", "#b:" or "#u:" and a path are a root of the page's own
        for srckey in ("other#a:x.md", "rev2#a:x.md", "re#a:x.md", "revx.md", "rev#", "rev#x:a.md", "rev#a:",
                       "rev#a", "rev#ab:x.md", "rev#/x", "rev##a:x.md"):
            self.assertIsNone(state.append_annotation("rev", self.note(srckey)), srckey)
            self.assertIsNone(state._append_removed_event("rev", {"op": "add", "id": "r_" + srckey, "srckey": srckey,
                                                                  "text": "t"}), srckey)
        self.assertEqual(state.load_annotations("rev"), [])

    def test_a_shared_legacy_log_keeps_each_pages_roots_apart(self):
        # a bare key's file can hold other keys' records from the old flattened naming
        os.makedirs(os.path.join(self.root, "state", "annotations"))
        with open(state.annotation_path("rev"), "w") as f:
            f.write("".join(json.dumps(self.note(k)) + "\n" for k in ("rev#a:x.md", "rev2#a:x.md", "rev")))
        self.assertEqual([n["srckey"] for n in state.load_annotations("rev")], ["rev#a:x.md", "rev"])


if __name__ == "__main__":
    unittest.main()
