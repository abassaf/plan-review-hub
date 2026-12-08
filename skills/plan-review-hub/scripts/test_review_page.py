#!/usr/bin/env python3
"""Tests for a review plan's page: its changed files' views, badges, the fallback,
snapshot containment and escaping (prh/review.py through pages.render_plan).

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_review_page.py
"""

import html
import html.parser
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import loader, pages, state  # noqa: E402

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
    def test_markdown_views_golden(self):
        page = self.page([self.entry("n.md", SMALL_BEFORE, SMALL_AFTER)])
        rb, ra = re.search(r"<div class='rs rb'([^>]*)>", page).group(1), re.search(r"<div class='rs ra'([^>]*)>", page).group(1)
        self.assertIn(SMALL_GOLDEN.format(rb=rb, ra=ra), page)

    def test_code_diff_golden(self):
        page = self.page([self.entry("x.md", "a\n", "b\n"), self.entry("c.py", "a\nb\nc\n", "a\nB\nc\nd")])
        rb = re.findall(r"<div class='rs rb'([^>]*)>", page)[1]
        ra = re.findall(r"<div class='rs ra'([^>]*)>", page)[1]
        self.assertIn(CODE_GOLDEN.format(rb=rb, ra=ra), page)

    def test_words_come_from_the_engine_and_its_meter(self):
        # the renderer never word-diffs on its own: it draws diff_markdown's words,
        # compared as the reader sees them (here, without the ** markers)
        from prh import diff, review
        before = "Keep **this** line and that one.\n\n| A | B |\n|---|---|\n| one | two |\n"
        after = "Keep **these** lines and that one.\n\n| A | B |\n|---|---|\n| one | three |\n"
        res = diff.diff_markdown(before, after, shown=lambda b: review._seen(b, review._Ink()))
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


class FileListTests(ReviewPageCase):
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
    """What a file costs to show is bounded before the work is done."""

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

    def test_inline_parsing_is_bounded(self):
        from prh import review
        # a block over the word-diff cap is never parsed: it shows as plain text
        long = "[" * 7200 + " **old**"
        with mock.patch.object(review, "inline_md", wraps=review.inline_md) as parse:
            out = review._views.__wrapped__("b.md", long + "\n", long.replace("old", "new") + "\n", "rev", 1)
        self.assertEqual(parse.call_count, 0)
        self.assertIn(" **old**</del>", out)  # literal: a whole replace, not parsed
        self.assertNotIn("<strong>", out)
        # each text is charged len * (count of "[" + 10) before it is parsed; one the
        # file's budget can't pay for shows as plain text, and later cheaper ones still fit
        lines = ["**a%d** [b](/c)" % i for i in range(5)]
        cost = len(lines[0]) * (1 + 10)  # one "["
        text = "\n\n".join(lines) + "\n\nend\n"  # "end" -> "fin": nothing to parse, so free
        with mock.patch.object(review, "INLINE_WORK", cost * 3 + cost // 2):
            out = review._views.__wrapped__("c.md", text, text.replace("end", "fin"), "rev", 1)
        rb = re.search(r"<div class='rs rb'.*?(?=<div class='rs ra')", out, re.S).group(0)
        ra = re.search(r"<div class='rs ra'.*", out, re.S).group(0)
        # the before side is drawn first: its first three are parsed, then nothing fits
        self.assertEqual((rb.count("<strong>"), ra.count("<strong>")), (3, 0))
        self.assertIn("**a3** [b](/c)", rb)
        ink = review._Ink()
        self.assertEqual(review._md("x" * 2001, ink), "x" * 2001)
        review._md("[a](/b) " * 10, ink)
        self.assertEqual(ink.left, review.INLINE_WORK - 80 * 20)
        review._md("plain words, nothing to parse", ink)
        self.assertEqual(ink.left, review.INLINE_WORK - 80 * 20)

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
        # a count reads no more than _COUNT_MAX, then says "more than"
        with mock.patch.object(review, "_COUNT_MAX", 3000000):
            page = self.page([self.entry("huge.txt", "ab\n" * 1000000, "ab\n" * 1000001)])
        self.assertIn("Too large to review here: more than 1,000,000 lines before, more than 1,000,000 after.", page)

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
        with mock.patch.object(review, "_WALK", False):
            self.refused(rels)
            self.assertEqual(review.snapshot(os.path.join(self.plans, "rev"), "after/deep/ok.md"), "fine\n")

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
        self.assertIn("<div class='prose' data-srckey='rev#a:new.md' data-srclabel='new.md'>", page)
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
