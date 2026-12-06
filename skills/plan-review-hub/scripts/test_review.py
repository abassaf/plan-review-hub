#!/usr/bin/env python3
"""Tests for review mode: the diff engine (prh/diff.py) and review_branch.py.

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_review.py
"""

import contextlib
import copy
import difflib
import io
import json
import ntpath
import os
import posixpath
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import diff, loader, markdown, pages  # noqa: E402
import review_branch  # noqa: E402

PERF_BUDGET_MS = 150   # plan 04 budget for a 1,000-line resume diff on 3.9

# Runs build_review and exits with status 9, as a kill would, right after
# file-system step number argv[2]: a folder made (os.mkdir, also inside
# os.makedirs), a file written (write_new), or plan.json's publish (os.link,
# then os.unlink of the temp file).
KILL_CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import review_branch
kill_at, done = int(sys.argv[2]), [0]

def counted(real):
    def call(*a, **kw):
        out = real(*a, **kw)
        done[0] += 1
        if done[0] == kill_at:
            os._exit(9)
        return out
    return call

os.mkdir = counted(os.mkdir)
os.link = counted(os.link)
os.unlink = counted(os.unlink)
review_branch.write_new = counted(review_branch.write_new)
review_branch.build_review(*json.loads(sys.argv[3]))
"""


def changed(ops):
    return [o for o in ops if o["op"] != "equal"]


def tags(tokens):
    return {t for t, _ in tokens}


# ─── markdown blocks ──────────────────────────────────────────────────────────

class ParseBlocksTests(unittest.TestCase):
    def test_block_types_and_wrapping(self):
        md = ("# Title\n\nFirst line of a paragraph\nwrapped onto two lines.\n\n"
              "- item one\n  continues here\n  - nested item\n3. third\n\n"
              "| a | b |\n|---|:-:|\n| 1 | 2 \\| x |\n\n```py title\ncode()\n```\n\n> quoted\n> more\n\n---\n")
        blocks = diff.parse_blocks(md)
        self.assertEqual([b["type"] for b in blocks],
                         ["heading", "paragraph", "list_item", "list_item", "list_item",
                          "table_row", "table_row", "table_row", "fence", "quote", "hr"])
        h, p, li, nested, num = blocks[:5]
        self.assertEqual((h["level"], h["content"]), (1, "Title"))
        self.assertEqual(p["content"], "First line of a paragraph wrapped onto two lines.")
        self.assertEqual((p["line"], p["end"]), (3, 4))
        self.assertEqual(li["content"], "item one continues here")
        self.assertEqual((nested["indent"], nested["ordered"]), (2, False))
        self.assertEqual((num["ordered"], num["start"], num["marker"]), (True, 3, "3."))
        self.assertTrue(blocks[6]["separator"])
        self.assertEqual(blocks[7]["cells"], ["1", "2 \\| x"])
        self.assertEqual((blocks[8]["lang"], blocks[8]["content"], blocks[8]["closed"]), ("py", "code()\n", True))
        self.assertEqual(blocks[9]["content"], "quoted more")
        # text is the exact source of each block
        lines = md.split("\n")
        for b in blocks:
            self.assertEqual(b["text"], "\n".join(lines[b["line"] - 1:b["end"]]))

    def test_unclosed_fence_runs_to_end(self):
        blocks = diff.parse_blocks("text\n\n~~~\nnot closed\n# not a heading\n")
        self.assertEqual(blocks[-1]["type"], "fence")
        self.assertFalse(blocks[-1]["closed"])
        self.assertEqual(blocks[-1]["content"], "not closed\n# not a heading\n")

    def test_frontmatter_block(self):
        blocks = diff.parse_blocks("---\ntitle: X\n---\n\nBody\n")
        self.assertEqual(blocks[0]["type"], "frontmatter")
        self.assertEqual(blocks[0]["pairs"], [("title", "X")])
        self.assertEqual(blocks[1]["content"], "Body")


class FrontmatterTests(unittest.TestCase):
    def test_simple_yaml(self):
        md = ('---\ntitle: "When your coding agent says it cost $0"\n'
              "date: 2026-12-03\ndraft: true\nsummary: 'It''s not free'\n"
              'tags: [agents, "cost, tracking", t3]\nauthors:\n  - Anthony\n  - "Claude"\n'
              "empty:\nurl: https://example.com/a:b # comment\n---\n# Body\n")
        pairs, body = diff.parse_frontmatter(md)
        self.assertEqual(pairs, [
            ("title", "When your coding agent says it cost $0"),
            ("date", "2026-12-03"), ("draft", "true"), ("summary", "It's not free"),
            ("tags", ["agents", "cost, tracking", "t3"]),
            ("authors", ["Anthony", "Claude"]), ("empty", ""),
            ("url", "https://example.com/a:b"),
        ])
        self.assertEqual(body, "# Body\n")

    def test_unknown_constructs_come_back_raw(self):
        md = "---\nnested:\n  a: 1\nblock: |\n  line\n# a comment\nflow: {a: 1}\n---\nx"
        pairs, body = diff.parse_frontmatter(md)
        self.assertEqual([k for k, _ in pairs], ["nested", "block", None, "flow"])
        for _, v in pairs:
            self.assertIsInstance(v, diff.RawText)
        self.assertEqual(pairs[0][1], "nested:\n  a: 1")
        self.assertEqual(body, "x")

    def test_no_frontmatter(self):
        for md in ("# Title\n", "---\nno closing line\n", ""):
            self.assertEqual(diff.parse_frontmatter(md), ([], md))


# ─── alignment goldens ────────────────────────────────────────────────────────

BULLETS = ["Led the %s migration across %d services with zero downtime" % (w, n)
           for w, n in zip(["auth", "billing", "search", "mobile", "payments", "reporting",
                            "inventory", "shipping", "identity", "analytics", "pricing", "support"],
                           range(3, 15))]


class AlignTests(unittest.TestCase):
    def test_one_edited_bullet_is_one_replace(self):
        before = "## Experience\n\n" + "\n".join("- " + b for b in BULLETS) + "\n"
        edited = list(BULLETS)
        edited[6] = "Led the inventory rebuild across 9 services with zero downtime and no rollbacks"
        after = "## Experience\n\n" + "\n".join("- " + b for b in edited) + "\n"
        r = diff.diff_markdown(before, after)
        ops = r["ops"]
        self.assertEqual(len(ops), 13)
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in changed(ops)], [("replace", 7, 7)])
        self.assertEqual(sum(1 for o in ops if o["op"] == "equal" and r["after"][o["b"]]["type"] == "list_item"), 11)
        words = changed(ops)[0]["words"]
        self.assertEqual(tags(words), {"equal", "del", "ins"})
        self.assertIn(("del", "migration"), words)
        self.assertIn(("ins", "rebuild"), words)
        self.assertIn(("ins", " and no rollbacks"), words)

    def test_reordered_list_is_moves(self):
        before = "\n".join("- " + b for b in BULLETS[:6]) + "\n"
        order = [0, 4, 1, 2, 5, 3]
        after = "\n".join("- " + BULLETS[i] for i in order) + "\n"
        r = diff.diff_markdown(before, after)
        kinds = [o["op"] for o in r["ops"]]
        self.assertNotIn("insert", kinds)
        self.assertNotIn("delete", kinds)
        self.assertNotIn("replace", kinds)
        moves = [o for o in r["ops"] if o["op"] == "move"]
        self.assertTrue(moves)
        for o in moves:
            self.assertEqual(o["score"], 1.0)
            self.assertEqual(r["before"][o["a"]]["content"], r["after"][o["b"]]["content"])
        # every after block appears exactly once, in order
        self.assertEqual([o["b"] for o in r["ops"]], list(range(6)))

    def test_moved_and_edited_paragraph(self):
        p1 = "The hub serves plans over the LAN with a token in every link."
        p2 = "Reviewers pick a verdict and answer each decision on the plan page."
        p3 = "Agents read feedback files and open one worktree per approved plan."
        before = "\n\n".join([p1, p2, p3]) + "\n"
        after = "\n\n".join([p3.replace("one worktree", "an isolated worktree"), p1, p2]) + "\n"
        ops = diff.diff_markdown(before, after)["ops"]
        self.assertEqual([o["op"] for o in ops], ["move", "equal", "equal"])
        self.assertLess(ops[0]["score"], 1.0)
        self.assertIn(("ins", "an isolated"), ops[0]["words"])

    def test_inserted_heading(self):
        before = "# Plan\n\nIntro text.\n\n## Risks\n\nNone.\n"
        after = "# Plan\n\nIntro text.\n\n## Rollout\n\n## Risks\n\nNone.\n"
        r = diff.diff_markdown(before, after)
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in changed(r["ops"])], [("insert", None, 2)])
        self.assertEqual(r["after"][2]["type"], "heading")
        self.assertEqual(r["after"][2]["level"], 2)

    def test_changed_table_row(self):
        before = "| Item | Cost |\n| --- | --- |\n| Hosting | $20 |\n| Domain | $15 |\n| Email | $6 |\n"
        after = before.replace("| Domain | $15 |", "| Domain | $18 |")
        r = diff.diff_markdown(before, after)
        ch = changed(r["ops"])
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in ch], [("replace", 3, 3)])
        self.assertEqual(r["after"][3]["type"], "table_row")
        self.assertEqual(r["after"][3]["cells"], ["Domain", "$18"])
        self.assertIn(("del", "15"), ch[0]["words"])
        self.assertIn(("ins", "18"), ch[0]["words"])

    def test_changed_fence(self):
        before = "Run it:\n\n```bash\npython3 serve.py --port 8770\necho done\n```\n"
        after = before.replace("--port 8770", "--port 8790 --host 127.0.0.1")
        r = diff.diff_markdown(before, after)
        ch = changed(r["ops"])
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in ch], [("replace", 1, 1)])
        code = ch[0]["code"]
        self.assertEqual((code["added"], code["removed"]), (1, 1))
        lines = code["hunks"][0]["lines"]
        self.assertEqual([l["tag"] for l in lines], ["-", "+", " "])
        self.assertTrue(lines[1]["words"])
        self.assertNotIn("words", ch[0])

    def test_deleted_block_and_renumbered_list(self):
        before = "1. one\n2. two\n3. three\n\nGone paragraph.\n"
        after = "1. one\n3. two\n4. three\n"
        ops = diff.diff_markdown(before, after)["ops"]
        self.assertEqual([o["op"] for o in ops], ["equal", "equal", "equal", "delete"])

    def test_identical_and_empty(self):
        self.assertEqual(changed(diff.diff_markdown("# A\n\ntext\n", "# A\n\ntext\n")["ops"]), [])
        self.assertEqual(diff.diff_markdown("", "")["ops"], [])
        self.assertEqual([o["op"] for o in diff.diff_markdown("", "new\n")["ops"]], ["insert"])


# ─── words ────────────────────────────────────────────────────────────────────

class WordDiffTests(unittest.TestCase):
    def test_round_trip(self):
        rng = random.Random(4)
        words = ["the", "agent", "cost", "$0", "—", "isn't", "450,000+", "  ", "\t", "\n",
                 "**bold**", "`code`", "naïve", "über", "日本語", "🙂", "a.b", "(x)", "", " "]
        samples = ["", " ", "same", "trailing space ", " leading", "a  b\n\nc",
                   "Hello, world!", "x" * 50]
        for _ in range(300):
            samples.append(" ".join(rng.choice(words) for _ in range(rng.randint(0, 25))))
        for a in samples:
            for b in (a, rng.choice(samples), a.replace("the", "a"), a + " more", a[: len(a) // 2],
                      "".join(rng.sample(a, len(a)))):
                out = diff.word_diff(a, b)
                self.assertEqual("".join(t for g, t in out if g != "ins"), a, (a, b, out))
                self.assertEqual("".join(t for g, t in out if g != "del"), b, (a, b, out))
                for i in range(1, len(out)):
                    self.assertNotEqual(out[i - 1][0], out[i][0])
                self.assertTrue(all(t for _, t in out))

    def test_change_reads_as_phrase(self):
        self.assertEqual(diff.word_diff("the quick brown fox", "a slow brown fox!"),
                         [("del", "the quick"), ("ins", "a slow"), ("equal", " brown fox"), ("ins", "!")])


# ─── code ─────────────────────────────────────────────────────────────────────

def render_hunks(result):
    out = []
    for h in result["hunks"]:
        out.append(h["header"])
        out.extend(l["tag"] + l["text"] for l in h["lines"])
    return out


class CodeDiffTests(unittest.TestCase):
    def test_matches_difflib_unified(self):
        rng = random.Random(7)
        base = ["line %d: %s" % (i, rng.choice(["alpha", "beta", "gamma"])) for i in range(120)]
        for trial in range(40):
            a = list(base)
            b = list(base)
            for _ in range(rng.randint(0, 8)):
                k = rng.randrange(len(b))
                choice = rng.random()
                if choice < 0.4:
                    b[k] = b[k] + " changed"
                elif choice < 0.7:
                    b.insert(k, "inserted %d" % trial)
                else:
                    del b[k]
            ta, tb = "\n".join(a) + "\n", "\n".join(b) + "\n"
            for ctx in (0, 1, 3, 5):
                expected = [l.rstrip("\n") for l in difflib.unified_diff(
                    ta.splitlines(True), tb.splitlines(True), n=ctx)][2:]
                result = diff.code_diff(ta, tb, context=ctx)
                self.assertEqual(render_hunks(result), expected)
                # line numbers count up through each hunk on both sides
                shown = 0
                for h in result["hunks"]:
                    o, n = h["old_start"], h["new_start"]
                    shown += h["hidden_before"]
                    self.assertEqual(o, shown + 1)
                    for l in h["lines"]:
                        if l["tag"] != "+":
                            self.assertEqual(l["old"], o)
                            o += 1
                        if l["tag"] != "-":
                            self.assertEqual(l["new"], n)
                            n += 1
                    self.assertEqual(o - h["old_start"], h["old_count"])
                    self.assertEqual(n - h["new_start"], h["new_count"])
                    shown = o - 1
                self.assertEqual(shown + result["hidden_after"], len(a))

    def test_collapsed_context_and_words(self):
        a = "".join("line %d\n" % i for i in range(1, 41))
        b = a.replace("line 20\n", "line twenty\n")
        r = diff.code_diff(a, b)
        self.assertEqual(len(r["hunks"]), 1)
        h = r["hunks"][0]
        self.assertEqual(h["header"], "@@ -17,7 +17,7 @@")
        self.assertEqual((h["hidden_before"], r["hidden_after"]), (16, 17))
        minus = [l for l in h["lines"] if l["tag"] == "-"][0]
        plus = [l for l in h["lines"] if l["tag"] == "+"][0]
        self.assertEqual(minus["text"][slice(*minus["words"][0])], "20")
        self.assertEqual(plus["text"][slice(*plus["words"][0])], "twenty")

    def test_reindented_block_pairs_line_for_line(self):
        r = diff.code_diff("x = 1\n  a()\n  b()\ny = 2\n", "x = 1\nif ok:\n    a()\n    b()\ny = 2\n")
        lines = r["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["words"]) for l in lines[1:-1]], [
            ("-", "  a()", [[0, 2]]), ("-", "  b()", [[0, 2]]),
            ("+", "if ok:", None), ("+", "    a()", [[0, 4]]), ("+", "    b()", [[0, 4]])])

    def test_unrelated_lines_get_no_word_ranges(self):
        r = diff.code_diff("import os\n", "completely different words here\n")
        self.assertEqual([l["words"] for l in r["hunks"][0]["lines"]], [None, None])

    def test_missing_final_newline(self):
        r = diff.code_diff("a\nb\n", "a\nb")
        lines = r["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["noeol"]) for l in lines if l["tag"] != " "],
                         [("-", "b", False), ("+", "b", True)])

    def test_new_and_deleted_files(self):
        r = diff.code_diff("", "x\ny\n")
        self.assertEqual(r["hunks"][0]["header"], "@@ -0,0 +1,2 @@")
        r = diff.code_diff("x\n", "")
        self.assertEqual(r["hunks"][0]["header"], "@@ -1 +0,0 @@")
        r = diff.code_diff("same\n", "same\n")
        self.assertEqual((r["hunks"], r["hidden_after"]), ([], 1))

    def test_too_large_falls_back(self):
        a = "".join("old %d\n" % i for i in range(3000))
        b = "".join("new %d\n" % i for i in range(3000))
        r = diff.code_diff(a, b)
        self.assertTrue(r["too_large"])
        self.assertEqual(r["hunks"], [])
        self.assertEqual((r["added"], r["removed"]), (3000, 3000))
        self.assertTrue(r["unified"].startswith("--- before\n+++ after\n@@ -1,3000 +1,3000 @@\n"))
        m = diff.diff_markdown(a, b)
        self.assertTrue(m["too_large"])
        self.assertEqual(m["ops"], [])
        self.assertIn("+new 2999\n", m["unified"])
        # 5,000 exactly is still structured
        small = diff.code_diff(a, a[: -len("old 2999\n")] + "".join("x %d\n" % i for i in range(4999)))
        self.assertEqual(small["added"] + small["removed"], 5000)
        self.assertFalse(small["too_large"])


# ─── review cycle 1 regressions (diff engine) ──────────────────────────────────

class DiffRegressionTests(unittest.TestCase):
    def test_fence_closure_and_list_start_are_changes(self):
        r = diff.diff_markdown("Text\n\n```py\ncode()\n```\n", "Text\n\n```py\ncode()\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])
        r = diff.diff_markdown("1. one\n2. two\n", "7. one\n8. two\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["replace", "equal"])
        # renumbering after the opening item is still not a change
        r = diff.diff_markdown("1. a\n2. b\n", "1. a\n5. b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "equal"])
        # a nested ordered list has its own start number
        r = diff.diff_markdown("1. a\n   1. x\n   2. y\n2. b\n", "1. a\n   3. x\n   4. y\n2. b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace", "equal", "equal"])

    def test_closed_fence_and_frontmatter_have_no_false_noeol(self):
        r = diff.diff_markdown("```\na\nb\n```\n", "```\na\nc\n```\n")
        lines = r["ops"][0]["code"]["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["noeol"]) for l in lines],
                         [(" ", "a", False), ("-", "b", False), ("+", "c", False)])
        r = diff.diff_markdown("---\ntitle: A\n---\n", "---\ntitle: B\n---\n")
        self.assertFalse(any(l["noeol"] for l in r["ops"][0]["code"]["hunks"][0]["lines"]))
        # an open fence's last line is the file's last line
        r = diff.diff_markdown("```\nprint(total)\nx = 1", "```\nprint(total)\nx = 2")
        self.assertTrue(r["ops"][0]["code"]["hunks"][0]["lines"][-1]["noeol"])
        r = diff.diff_markdown("```\nprint(total)\nx = 1\n", "```\nprint(total)\nx = 2\n")
        self.assertFalse(r["ops"][0]["code"]["hunks"][0]["lines"][-1]["noeol"])

    def test_code_pairs_similar_lines_not_offsets(self):
        r = diff.code_diff("def f():\n    return total\n    return count\n",
                           "def f():\n    import os\n    return total + tax\n    return count - 1\n")
        self.assertEqual([(l["tag"], l["text"], l["words"]) for l in r["hunks"][0]["lines"]], [
            (" ", "def f():", None),
            ("-", "    return total", []), ("-", "    return count", []),
            ("+", "    import os", None),
            ("+", "    return total + tax", [[16, 22]]), ("+", "    return count - 1", [[16, 20]])])

    def test_frontmatter_needs_a_key_value_block(self):
        md = "---\nJust some body text.\n---\n"
        self.assertEqual([b["type"] for b in diff.parse_blocks(md)], ["hr", "paragraph", "hr"])
        self.assertEqual(diff.parse_frontmatter(md), ([], md))
        fm = diff.parse_blocks("---\n# a comment\ntitle: X\ntags:\n  - a\n---\nBody\n")
        self.assertEqual([b["type"] for b in fm], ["frontmatter", "paragraph"])

    def test_table_without_leading_pipes(self):
        blocks = diff.parse_blocks("Name | Cost\n--- | ---\nHosting | $20\n\nAfter.\n")
        self.assertEqual([b["type"] for b in blocks], ["table_row"] * 3 + ["paragraph"])
        self.assertEqual((blocks[0]["cells"], blocks[1]["separator"], blocks[2]["cells"]),
                         (["Name", "Cost"], True, ["Hosting", "$20"]))
        self.assertEqual([b["type"] for b in diff.parse_blocks("a | b\nplain\n")], ["paragraph"])

    def test_align_leaves_the_callers_blocks_untouched(self):
        ba = diff.parse_blocks("- " + "\n- ".join(BULLETS[:5]) + "\n\nA paragraph here.\n")
        bb = diff.parse_blocks("- " + "\n- ".join(reversed(BULLETS[:5])) + "\n\nA paragraph there.\n")
        snap = copy.deepcopy((ba, bb))
        diff.align(ba, bb)
        self.assertEqual((ba, bb), snap)

    def test_repetitive_input_falls_back_fast(self):
        a = "".join("line %d\n" % (i % 10) for i in range(3300))
        b = "".join("line %d\n" % (i % 7) for i in range(3300))
        for fn in (diff.diff_markdown, diff.code_diff):
            t0 = time.perf_counter()
            r = fn(a, b)
            ms = (time.perf_counter() - t0) * 1000
            self.assertTrue(r["too_large"])
            self.assertIn("+line 6\n", r["unified"])
            self.assertLess(ms, 1500, fn.__name__)
        # a long file with one change in the middle stays structured
        big = ["unique line %d\n" % i for i in range(20000)]
        edited = list(big)
        edited[10000] = "changed\n"
        r = diff.code_diff("".join(big), "".join(edited))
        self.assertEqual([h["header"] for h in r["hunks"]], ["@@ -9998,7 +9998,7 @@"])
        self.assertEqual((r["hunks"][0]["hidden_before"], r["hidden_after"]), (9997, 9996))


# ─── review cycle 3 regressions (diff engine) ─────────────────────────────────

class DiffCycle3Tests(unittest.TestCase):
    def test_list_delimiter_change_starts_a_new_list(self):
        r = diff.diff_markdown("1. first\n7) second\n", "1. first\n8) second\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])
        r = diff.diff_markdown("1. a\n2. b\n", "1. a\n2) b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])

    def test_empty_or_comment_only_block_is_not_frontmatter(self):
        for md in ("---\n---\nBody\n", "---\n\n# just a comment\n---\nBody\n"):
            self.assertEqual(diff.parse_frontmatter(md), ([], md))
            self.assertNotEqual(diff.parse_blocks(md)[0]["type"], "frontmatter")

    def test_repetitive_12000_lines_fall_back_within_budget(self):
        # every line occurs 120 times on each side: no count difference to stop
        # early, and too many candidates for the metered matcher
        a = "".join("l%d\n" % (i % 100) for i in range(12000))
        b = "".join("l%d\n" % ((i * 7) % 100) for i in range(12000))
        for fn in (diff.code_diff, diff.diff_markdown):
            t0 = time.perf_counter()
            r = fn(a, b)
            ms = (time.perf_counter() - t0) * 1000
            self.assertTrue(r["too_large"])
            self.assertTrue(r["unified"].startswith("--- before\n+++ after\n@@ -1,12000 +1,12000 @@\n l0\n-l1\n"))
            self.assertLess(ms, 1500, fn.__name__)

    def test_hunks_anchor_after_the_shared_prefix_and_suffix(self):
        # the shared suffix "x" is matched first, so the insertion is one hunk
        # before it; difflib anchors the old "x" first and splits it in two
        r = diff.code_diff("x\n", "y\nx\nx\n", context=0)
        self.assertEqual(render_hunks(r), ["@@ -0,0 +1,2 @@", "+y", "+x"])
        theirs = [l for l in difflib.unified_diff(["x\n"], ["y\n", "x\n", "x\n"], n=0) if l.startswith("@@")]
        self.assertEqual(len(theirs), 2)
        r = diff.code_diff("a\nx\nb\n", "a\nx\nx\nb\n", context=0)
        self.assertEqual(render_hunks(r), ["@@ -2,0 +3 @@", "+x"])

    def test_pair_cap_still_highlights_reindented_lines(self):
        old = "".join("old line number %d\n" % i for i in range(60)) + "  keep(total)\n"
        new = "".join("brand new text %d\n" % i for i in range(60)) + "    keep(total)\n"
        lines = diff.code_diff(old, new)["hunks"][0]["lines"]
        self.assertEqual([l["words"] for l in lines if "keep" in l["text"]], [[[0, 2]], [[0, 4]]])
        self.assertTrue(all(l["words"] is None for l in lines if "keep" not in l["text"]))


# ─── performance ──────────────────────────────────────────────────────────────

def check_unified(test, unified, before, after):
    """Fail unless unified is a valid unified diff of before -> after: each
    header's counts match its lines, the lines are the files' own lines (split
    on "\\n" only), and "\\ No newline" follows only an unterminated last line."""
    def lines(text):
        out = [l + "\n" for l in text.split("\n")]
        out[-1] = out[-1][:-1]
        return out if out[-1] else out[:-1]
    a, b = lines(before), lines(after)
    rows = unified.split("\n")
    test.assertEqual(rows[:2], ["--- before", "+++ after"])
    test.assertEqual(rows.pop(), "")
    i = 2
    while i < len(rows):
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@$", rows[i])
        test.assertTrue(m, rows[i])
        os_, oc, ns, nc = (int(x) if x is not None else 1 for x in m.groups())
        old, new, last = [], [], []
        i += 1
        while i < len(rows) and not rows[i].startswith("@@"):
            row = rows[i]
            if row.startswith("\\"):
                test.assertEqual(row, "\\ No newline at end of file")
                test.assertTrue(last)
                for side in last:
                    side[-1] = side[-1][:-1]
            else:
                test.assertIn(row[:1], (" ", "-", "+"), repr(row))
                last = [side for side, tags in ((old, " -"), (new, " +")) if row[0] in tags]
                for side in last:
                    side.append(row[1:] + "\n")
            i += 1
        oi, ni = (os_ - 1 if oc else os_), (ns - 1 if nc else ns)
        test.assertEqual(old, a[oi:oi + oc])
        test.assertEqual(new, b[ni:ni + nc])


class LineEndingTests(unittest.TestCase):
    """A change to a line's ending or to a fence's blank lines is a change."""

    def test_a_cr_change_shows_in_code_rows(self):
        rows = [l for h in diff.code_diff("foo\r\nbar\n", "foo\nbar\n")["hunks"] for l in h["lines"]]
        changed = [(r["tag"], r["text"], r["words"]) for r in rows if r["tag"] != " "]
        self.assertEqual(changed, [("-", "foo\r", [[3, 4]]), ("+", "foo", [])])
        lone = [l for h in diff.code_diff("foo\r", "foo")["hunks"] for l in h["lines"]]
        self.assertEqual([(r["text"], r["words"]) for r in lone], [("foo\r", [[3, 4]]), ("foo", [])])

    def test_fence_bodies_keep_their_line_endings(self):
        cases = [("```\n```\n", "```\n\n```\n"),              # a blank line in an empty fence
                 ("text\n\n```\nx", "text\n\n```\nx\n"),       # a final LF in an unclosed fence
                 ("```\r\nx\r\n```\r\n", "```\r\nx\n```\r\n"),  # CRLF to LF inside a fence
                 ("---\na: 1\r\n---\n# T\n", "---\na: 1\n---\n# T\n")]  # and inside frontmatter
        for before, after in cases:
            res = diff.diff_markdown(before, after)
            self.assertNotEqual([op["op"] for op in res["ops"] if op["op"] != "equal"], [], (before, after))
            code = [op["code"] for op in res["ops"] if "code" in op]
            if code:
                rows = [l for h in code[0]["hunks"] for l in h["lines"] if l["tag"] != " "]
                self.assertTrue(rows, (before, after))
        self.assertEqual([op["op"] for op in diff.diff_markdown("```\nx\n```\n", "```\nx\n```\n")["ops"]],
                         ["equal"])


class DiffRedesignTests(unittest.TestCase):
    def test_line_separators_inside_a_line_keep_diffs_valid(self):
        # Sol's finding 6: splitlines() split on U+2028 and friends, so the
        # fallback gained lines and a false "No newline" marker mid-hunk.
        before = "one\ntwo \u2028 still two\nthree \x0c \x1c \x85 \r still three\r\nfour\n"
        after = before.replace("one", "ONE").replace("four", "FOUR") + "five"
        for context in (0, 1, 3):
            res = diff.code_diff(before, after, context=context, max_changed=0)
            self.assertTrue(res["too_large"])
            check_unified(self, res["unified"], before, after)
        res = diff.diff_markdown(before, after, max_changed=0)
        self.assertTrue(res["too_large"])
        check_unified(self, res["unified"], before, after)
        # the structured diff sees the same five lines; only the last lacks "\n"
        res = diff.code_diff(before, after)
        rows = [l for h in res["hunks"] for l in h["lines"]]
        self.assertEqual([(l["tag"], l["old"], l["new"]) for l in rows],
                         [("-", 1, None), ("+", None, 1), (" ", 2, 2), (" ", 3, 3),
                          ("-", 4, None), ("+", None, 4), ("+", None, 5)])
        self.assertEqual([l["noeol"] for l in rows], [False] * 6 + [True])
        self.assertEqual(rows[2]["text"], "two \u2028 still two")


def resume_pair(n_lines=1000, seed=11):
    """A generated ~1,000-line resume and an edited copy (bullets reworded,
    inserted, deleted and moved; a table cell and a fence changed)."""
    rng = random.Random(seed)
    verbs = ["Led", "Built", "Shipped", "Designed", "Migrated", "Automated", "Mentored", "Reduced"]
    things = ["the billing platform", "a React Native app", "CI pipelines", "the data warehouse",
              "an agent orchestration layer", "on-call tooling", "the design system"]
    out = ["---", "title: Resume", "date: 2026-12-01", "tags: [resume, engineering]", "---", "",
           "# Anthony Example", "", "AI enablement specialist and full-stack developer.", ""]
    job = 0
    while len(out) < n_lines:
        job += 1
        out += ["## Role %d at Company %d" % (job, job), "",
                "Worked across product and platform teams on %s, with a focus on reliability"
                " and developer experience." % rng.choice(things), "wrapped second line of the intro.", ""]
        for _ in range(rng.randint(8, 14)):
            out.append("- %s %s for %d teams, cutting costs by %d%%." % (
                rng.choice(verbs), rng.choice(things), rng.randint(2, 40), rng.randint(5, 60)))
        out += ["", "| Year | Impact |", "| --- | --- |", "| 20%d | %d users |" % (job % 30, rng.randint(100, 9000)), ""]
        if job % 5 == 0:
            out += ["```bash", "make deploy ENV=prod", "```", ""]
    before = out[:n_lines]
    after = list(before)
    for k in range(len(after)):
        if after[k].startswith("- ") and rng.random() < 0.08:
            after[k] = after[k].replace("teams", "squads").replace("cutting", "trimming")
        elif after[k].startswith("| 20") and rng.random() < 0.3:
            after[k] = after[k].replace("users", "active users")
    for _ in range(10):
        k = rng.randrange(len(after))
        if after[k].startswith("- "):
            after.insert(k, "- Added a new bullet about %s." % rng.choice(things))
    for _ in range(8):
        k = rng.randrange(len(after))
        if after[k].startswith("- "):
            del after[k]
    bullets = [k for k, l in enumerate(after) if l.startswith("- ")]
    a, b = bullets[10], bullets[-10]
    after[a], after[b] = after[b], after[a]
    after = [l.replace("make deploy ENV=prod", "make deploy ENV=production") for l in after]
    return "\n".join(before) + "\n", "\n".join(after) + "\n"


class PerformanceTests(unittest.TestCase):
    def test_resume_diff_budget(self):
        before, after = resume_pair()
        self.assertGreaterEqual(before.count("\n"), 1000)
        runs = []
        for _ in range(5):
            t0 = time.perf_counter()
            full = diff.diff_markdown(before, after)
            runs.append((time.perf_counter() - t0) * 1000)
        best = min(runs)
        counts = {}
        for o in full["ops"]:
            counts[o["op"]] = counts.get(o["op"], 0) + 1
        sys.stderr.write("\n[perf] Python %s: 1,000-line resume diff_markdown best %.1f ms, "
                         "median %.1f ms; ops %s\n" % (
                             sys.version.split()[0], best, sorted(runs)[2],
                             json.dumps(counts, sort_keys=True)))
        self.assertFalse(full["too_large"])
        self.assertGreater(counts.get("replace", 0), 5)
        self.assertGreater(counts.get("move", 0), 0)
        self.assertLess(best, PERF_BUDGET_MS)


# ─── generator ────────────────────────────────────────────────────────────────

def run_git(repo, *args, input=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", repo, *args], input=input, capture_output=True,
                          check=True, env=env).stdout.decode()


RENAMED = "".join("Line %d of a long document that keeps its content when renamed.\n" % i for i in range(30))
REFUSED = "already exists. Refresh isn't supported yet: use a new --id, or move the old folder away."


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="prh-review-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        self.plans = os.path.join(self.tmp, "plans")
        os.makedirs(self.repo)
        run_git(self.repo, "init", "-q", "-b", "main")
        self.write("keep.md", "# Keep\n")
        self.write("edit.md", "# Edit\n\n- one\n- two\n")
        self.write("gone.md", "bye\n")
        self.write("docs/old-name.md", RENAMED)
        self.write("img.bin", b"\x89PNG\x00\x01\x02")
        self.commit("base")
        run_git(self.repo, "checkout", "-q", "-b", "t3/feature")
        self.write("edit.md", "# Edit\n\n- one\n- two, edited\n")
        os.remove(os.path.join(self.repo, "gone.md"))
        os.makedirs(os.path.join(self.repo, "notes"))
        os.rename(os.path.join(self.repo, "docs/old-name.md"), os.path.join(self.repo, "notes/new-name.md"))
        self.write("added.md", "new file\n")
        self.write("img.bin", b"\x89PNG\x00\x09")
        self.commit("feature work")
        run_git(self.repo, "checkout", "-q", "main")
        self.write("keep.md", "# Keep\n\nmain moved on\n")
        self.commit("main moves")

    def write(self, rel, data):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(path, mode) as f:
            f.write(data)

    def commit(self, msg):
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", msg)

    def repo_state(self):
        files = sorted(os.path.relpath(os.path.join(d, f), self.repo)
                       for d, dirs, fs in os.walk(self.repo) if ".git" not in d.split(os.sep) for f in fs)
        return (run_git(self.repo, "rev-parse", "HEAD"), run_git(self.repo, "for-each-ref"),
                run_git(self.repo, "status", "--porcelain", "--ignored"),
                run_git(self.repo, "stash", "list"), files)

    def build(self, **kw):
        args = dict(repo=self.repo, base="main", head="t3/feature", pr="https://github.com/o/r/pull/17",
                    plans=self.plans)
        args.update(kw)
        return review_branch.build_review(args.pop("repo"), args.pop("base"), args.pop("head"),
                                          args.pop("pr"), args.pop("plans"), **args)

    def load(self, plan_dir):
        with open(os.path.join(plan_dir, "plan.json")) as f:
            return json.load(f)

    def read(self, plan_dir, rel, mode="r"):
        with open(os.path.join(plan_dir, rel), mode) as f:
            return f.read()

    def snap(self, plan_dir, path, side="after"):
        """The snapshot plan.json points at for path's side."""
        entry = [e for e in self.load(plan_dir)["docs"] if isinstance(e, dict) and e["path"] == path][0]
        return self.read(plan_dir, entry[side])

    def tree(self, root):
        """root and everything under it, links not followed: mode, mtime in
        ns, and the bytes of each file (the target of each link)."""
        out = {}
        paths = [root] + [os.path.join(d, n) for d, dirs, fs in os.walk(root) for n in dirs + fs]
        for path in paths:
            st = os.lstat(path)
            data = None
            if stat.S_ISREG(st.st_mode):
                with open(path, "rb") as f:
                    data = f.read()
            elif stat.S_ISLNK(st.st_mode):
                data = os.readlink(path)
            out[os.path.relpath(path, root)] = (st.st_mode, st.st_mtime_ns, data)
        return out

    def files(self, root):
        """Every file under root, by "/"-separated path, with its bytes."""
        return {k.replace(os.sep, "/"): v[2] for k, v in self.tree(root).items() if stat.S_ISREG(v[0])}

    def plumbing_commit(self, ref, entries, parent="main", msg="plumbing"):
        """Commit parent's tree with top-level entries [(mode, type, data or sha,
        name bytes)] added or replaced (mode None removes name), built with git plumbing so names the file
        system would reject still work."""
        listing = subprocess.run(["git", "-C", self.repo, "ls-tree", "-z", parent],
                                 capture_output=True, check=True).stdout
        rows = {r.split(b"\t", 1)[1]: r for r in listing.split(b"\0") if r}
        for mode, kind, data, name in entries:
            if mode is None:
                del rows[name]
                continue
            sha = data if kind != "blob" else run_git(self.repo, "hash-object", "-w", "--stdin", input=data).strip()
            rows[name] = b"%s %s %s\t%s" % (mode, kind.encode(), sha.encode(), name)
        tree = run_git(self.repo, "mktree", "-z", input=b"".join(r + b"\0" for r in rows.values())).strip()
        sha = run_git(self.repo, "commit-tree", tree, "-p", parent, "-m", msg).strip()
        run_git(self.repo, "update-ref", "refs/heads/" + ref, sha)
        return sha

    def test_statuses_snapshots_and_contract(self):
        state = self.repo_state()
        plan_dir = self.build()
        self.assertEqual(state, self.repo_state(), "the repository must be left untouched")
        self.assertEqual(os.path.basename(plan_dir), "t3-feature")
        plan = self.load(plan_dir)
        self.assertEqual(list(plan), ["id", "kind", "title", "tagline", "branch", "review", "generatedAt",
                                      "docs", "decisions"])
        self.assertEqual(plan["kind"], "review")
        self.assertEqual(plan["id"], "t3-feature")
        self.assertEqual(plan["decisions"], [])
        self.assertEqual(plan["title"], "Review: t3/feature")
        self.assertEqual(plan["tagline"], "5 files changed, +2 −2, t3/feature against main.")
        rv = plan["review"]
        self.assertEqual(rv["headSha"], run_git(self.repo, "rev-parse", "t3/feature").strip())
        self.assertEqual(rv["baseSha"], run_git(self.repo, "rev-parse", "main").strip())
        self.assertEqual(rv["mergeBase"], run_git(self.repo, "merge-base", "main", "t3/feature").strip())
        self.assertEqual((rv["base"], rv["head"], rv["pr"]), ("main", "t3/feature", "https://github.com/o/r/pull/17"))
        self.assertEqual(rv["repo"], os.path.realpath(self.repo))
        self.assertEqual(sorted(rv), ["base", "baseSha", "head", "headSha", "mergeBase", "pr", "repo"])
        self.assertEqual(plan["docs"][0], "summary.md")
        entries = {e["path"]: e for e in plan["docs"][1:]}
        self.assertEqual(entries["added.md"], {"path": "added.md", "status": "A", "before": None,
                                               "after": "after/added.md", "added": 1, "removed": 0,
                                               "oldMode": None, "newMode": "100644", "generated": True})
        self.assertEqual(entries["edit.md"]["status"], "M")
        self.assertEqual(entries["gone.md"], {"path": "gone.md", "status": "D", "before": "before/gone.md",
                                              "after": None, "added": 0, "removed": 1,
                                              "oldMode": "100644", "newMode": None, "generated": True})
        ren = entries["notes/new-name.md"]
        self.assertEqual((ren["status"], ren["old"], ren["before"], ren["after"]),
                         ("R", "docs/old-name.md", "before/docs/old-name.md", "after/notes/new-name.md"))
        self.assertEqual(entries["img.bin"], {"path": "img.bin", "status": "binary", "change": "M",
                                              "before": None, "after": None, "oldMode": "100644",
                                              "newMode": "100644", "generated": True})
        self.assertNotIn("keep.md", entries, "changes on main after the merge-base are not part of the review")
        # snapshots are exact
        self.assertEqual(self.snap(plan_dir, "edit.md", "before"), "# Edit\n\n- one\n- two\n")
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(self.snap(plan_dir, "notes/new-name.md"), RENAMED)
        self.assertEqual(sorted(self.files(plan_dir)), sorted([
            "plan.json", "summary.md", "before/edit.md", "after/edit.md", "before/gone.md",
            "after/added.md", "before/docs/old-name.md", "after/notes/new-name.md"]),
            "no binary snapshots, no leftover temp files")
        summary = self.read(plan_dir, "summary.md")
        self.assertRegex(summary, r'(?m)^[0-9a-f]{12} "feature work"$')
        self.assertRegex(summary, r'(?m)^M binary +"img\.bin"$')
        self.assertRegex(summary, r'(?m)^R \+0 −0 +"docs/old-name\.md" → "notes/new-name\.md"$')
        self.assertRegex(summary, r'(?m)^head +"t3/feature" at [0-9a-f]{12}$')
        self.assertRegex(summary, r'(?m)^pull request "https://github\.com/o/r/pull/17"$')

    def test_refuses_path_escape(self):
        # A crafted tree with a ".." directory: git diff reports "../escape.md".
        blob = run_git(self.repo, "hash-object", "-w", "--stdin", input=b"pwned\n").strip()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tescape.md\n" % blob).encode()).strip()
        base_tree = run_git(self.repo, "rev-parse", "main^{tree}").strip()
        listing = run_git(self.repo, "ls-tree", base_tree)
        tree = run_git(self.repo, "mktree", input=(listing + "040000 tree %s\t..\n" % inner).encode()).strip()
        evil = run_git(self.repo, "commit-tree", tree, "-p", "main", "-m", "evil").strip()
        run_git(self.repo, "update-ref", "refs/heads/evil", evil)
        state = self.repo_state()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(head="evil")
        self.assertIn("escape", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "evil")))
        self.assertEqual(state, self.repo_state())

    def test_safe_target(self):
        root = os.path.join(self.tmp, "plan")
        for bad in ("", "/etc/passwd", "../x", "a/../../x", "a/./b", "a//b", "a\\..\\b", "a\0b", "a/"):
            with self.assertRaises(review_branch.ReviewError):
                review_branch.safe_target(root, bad)
        for good in ("a.md", "docs/a b.md", "..hidden", "a/..b/c", "ünï/çødé.md"):
            self.assertEqual(review_branch.safe_target(root, good), os.path.join(root, *good.split("/")))
        # legal with POSIX paths, refused only with the Windows rules below
        for good in ("CON", "con.txt", "COM¹", "a:b.md", "trail.", "trail ", "q?.md"):
            self.assertEqual(review_branch.safe_target("/plans/p", good, posixpath), "/plans/p/" + good)

    def test_windows_rules_via_ntpath(self):
        root = "C:\\plans\\t3-feature"
        for bad in ("a:b.md", "C:x.md", "notes.md:stream", "x\\y.md", "CON", "con.txt", "Com1.tar.gz",
                    "lpt9", "AUX .md", "nul", "dir/PRN/x.md", "trail.", "trail ", "dir./x.md", "dir /x.md",
                    "a<b.md", "q?.md", "pipe|.md", "tab\there.md", "../x", "a/../../x",
                    "COM¹", "com².txt", "LPT³", "lpt¹.md", "dir/Com³/x.md"):
            with self.assertRaises(review_branch.ReviewError, msg=bad):
                review_branch.safe_target(root, bad, ntpath)
        for good in ("console.md", "COM10.md", "com0", "lpt.md", "CONx", ".hidden", "a.b.c", "naïve.md",
                     "docs/a b.md", "x.CON", "COM⁴", "LPT²x"):
            self.assertEqual(review_branch.safe_target(root, good, ntpath),
                             ntpath.join(root, *good.split("/")), good)
        # containment alone: without the Windows rules, a drive-relative
        # segment would join onto another drive
        bare = types.SimpleNamespace(**{k: getattr(ntpath, k) for k in dir(ntpath) if not k.startswith("__")})
        self.assertEqual(bare.join(root, "before", "D:evil.md"), "D:evil.md")
        with self.assertRaises(review_branch.ReviewError):
            review_branch.safe_target(root, "D:evil.md", bare)
        self.assertEqual(review_branch.safe_target(root, "ok.md", bare), root + "\\ok.md")

    def test_names_windows_reserves_still_work_here(self):
        if os.name == "nt":
            self.skipTest("these names are refused on Windows")
        self.plumbing_commit("win", [(b"100644", "blob", b"device\n", b"con.txt"),
                                     (b"100644", "blob", b"dot\n", b"trail."),
                                     (b"100644", "blob", b"colon\n", b"a:b.md")])
        plan_dir = self.build(head="win")
        self.assertEqual([self.snap(plan_dir, n) for n in ("con.txt", "trail.", "a:b.md")],
                         ["device\n", "dot\n", "colon\n"])

    def test_existing_destination_is_refused_untouched(self):
        plan_dir = os.path.join(self.plans, "t3-feature")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)

        def empty():
            os.makedirs(plan_dir)

        def hand_written():
            for rel, data in (("plan.json", b'{"id": "t3-feature", "title": "Mine", "docs": []}'),
                              ("notes.md", b"mine\n"), ("before/edit.md", b"by hand\n"),
                              ("after/deep/x.md", b"x\n")):
                path = os.path.join(plan_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
            os.symlink(outside, os.path.join(plan_dir, "link"))

        def partial():  # what a killed first run leaves: no plan.json
            for rel in ("before/edit.md", "after/edit.md", "summary.md", "plan.json.tmp"):
                path = os.path.join(plan_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    f.write("old run\n")

        def a_file():
            os.makedirs(self.plans)
            with open(plan_dir, "w") as f:
                f.write("a file\n")

        def dangling_link():
            os.makedirs(self.plans)
            os.symlink(os.path.join(self.tmp, "missing"), plan_dir)

        for make in (empty, hand_written, partial, a_file, dangling_link):
            shutil.rmtree(self.plans, ignore_errors=True)
            make()
            os.utime(plan_dir, ns=(1, 1), follow_symlinks=False)  # an mtime any write would change
            state = self.tree(self.plans)
            with mock.patch.object(review_branch, "git", side_effect=AssertionError("git ran")), \
                    self.assertRaises(review_branch.ReviewError, msg=make.__name__) as cm:
                self.build()
            self.assertEqual(str(cm.exception), plan_dir + " " + REFUSED)
            self.assertEqual(self.tree(self.plans), state, make.__name__)
            # the same answer when the folder appears after the first check
            with mock.patch.object(review_branch.os.path, "lexists", return_value=False), \
                    self.assertRaises(review_branch.ReviewError, msg=make.__name__) as cm:
                self.build()
            self.assertIn(REFUSED, str(cm.exception))
            self.assertEqual(self.tree(self.plans), state, make.__name__)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--head", "t3/feature",
                                                 "--plans", self.plans]), 1)
        self.assertEqual(err.getvalue(), "review_branch: %s %s\n" % (plan_dir, REFUSED))
        self.assertNotIn("delete", err.getvalue().lower())

    def test_killed_first_run_has_no_plan_json_until_the_last_step(self):
        ref_dir = self.build(plans=os.path.join(self.tmp, "plans-ref"))
        expected = self.files(ref_dir)
        expected_plan = json.loads(expected.pop("plan.json"))
        expected_plan.pop("generatedAt")
        plan_dir = os.path.join(self.plans, "t3-feature")
        args = json.dumps([self.repo, "main", "t3/feature", "https://github.com/o/r/pull/17", self.plans])
        finished = []
        for kill_at in range(1, 100):
            where = "killed after step %d" % kill_at
            shutil.rmtree(self.plans, ignore_errors=True)
            proc = subprocess.run([sys.executable, "-c", KILL_CHILD, HERE, str(kill_at), args],
                                  capture_output=True)
            if proc.returncode == 0:
                break
            self.assertEqual(proc.returncode, 9, proc.stderr.decode())
            if os.path.exists(os.path.join(plan_dir, "plan.json")):
                finished.append(kill_at)
                continue
            with mock.patch.dict(loader.CFG, {"plansDir": self.plans}):
                self.assertEqual(loader._load_generic(self.plans), [], where)
            if not os.path.lexists(plan_dir):  # killed after making plans/
                continue
            got = self.files(plan_dir)
            for rel, data in got.items():  # every file written so far is complete
                if rel == "plan.json.tmp":
                    rel, data = "plan.json", json.loads(data)
                    data.pop("generatedAt")
                self.assertEqual(data, expected_plan if rel == "plan.json" else expected[rel], where)
            state = self.tree(self.plans)
            with self.assertRaises(review_branch.ReviewError) as cm:
                self.build()
            self.assertIn(REFUSED, str(cm.exception), where)
            self.assertEqual(self.tree(self.plans), state, where)
        self.assertGreater(kill_at, 12)
        # plan.json appears at the link, the last step but one; the last removes the temp name
        self.assertEqual(finished, [kill_at - 2, kill_at - 1], "plan.json appeared before the link")
        got = self.files(plan_dir)
        plan = json.loads(got.pop("plan.json"))
        plan.pop("generatedAt")
        self.assertEqual((got, plan), (expected, expected_plan))
        with mock.patch.dict(loader.CFG, {"plansDir": self.plans}):
            self.assertEqual([p["id"] for p in loader._load_generic(self.plans)], ["t3-feature"])
        # a write that fails part way says what is left and how to go on
        shutil.rmtree(self.plans)
        with mock.patch.object(review_branch, "write_new", side_effect=OSError("disk full")), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("without a plan.json, so the hub ignores it. Use a new --id, or move the folder aside.",
                      str(cm.exception))
        self.assertNotIn("remove", str(cm.exception).lower())
        self.assertFalse(os.path.exists(os.path.join(plan_dir, "plan.json")))

    def test_hostile_repo_config_changes_nothing(self):
        if os.name == "nt":
            self.skipTest("the recording programs are shell scripts")
        # two edited renames (inexact, so diff.renameLimit matters), a file
        # patience diffs as -4 +4 where myers gives -2 +2, then a signed head
        # commit with a non-ASCII subject
        doc = lambda tag: "".join("%s line %d of a renamed file\n" % (tag, i) for i in range(20)).encode()
        self.plumbing_commit("cfg-base", [(b"100644", "blob", doc(b"a"), b"a1.md"),
                                          (b"100644", "blob", doc(b"b"), b"b1.md"),
                                          (b"100644", "blob", b"u1\nc\nc\nc\nu2\n", b"algo.md")])
        parent = self.plumbing_commit("cfg-head", [
            (None, None, None, b"a1.md"), (None, None, None, b"b1.md"),
            (b"100644", "blob", doc(b"a") + b"edited\n", b"a2.md"),
            (b"100644", "blob", doc(b"b") + b"edited\n", b"b2.md"),
            (b"100644", "blob", b"u2\nc\nc\nc\nu1\n", b"algo.md")], parent="cfg-base")
        tree = run_git(self.repo, "rev-parse", "cfg-head^{tree}").strip()
        signed = run_git(self.repo, "hash-object", "-t", "commit", "-w", "--stdin", input=(
            "tree %s\nparent %s\nauthor T <t@example.com> 1700000000 +0000\n"
            "committer T <t@example.com> 1700000000 +0000\n"
            "gpgsig -----BEGIN PGP SIGNATURE-----\n \n ZmFrZQ==\n -----END PGP SIGNATURE-----\n\n"
            "signed café work\n" % (tree, parent)).encode()).strip()
        run_git(self.repo, "update-ref", "refs/heads/cfg-head", signed)
        build = lambda **kw: self.files(self.build(base="cfg-base", head="cfg-head", **kw))
        clean = build(plans=os.path.join(self.tmp, "plans-ref"))
        entries = {e["path"]: e for e in json.loads(clean["plan.json"])["docs"][1:]}
        self.assertEqual([(p, e["status"], e["added"], e["removed"]) for p, e in sorted(entries.items())],
                         [("a2.md", "R", 1, 0), ("algo.md", "M", 2, 2), ("b2.md", "R", 1, 0)])

        marker = os.path.join(self.tmp, "ran.txt")
        tool = os.path.join(self.tmp, "tool.sh")
        with open(tool, "w") as f:
            f.write('#!/bin/sh\necho "$0 $*" >> "%s"\nexit 0\n' % marker)
        os.chmod(tool, 0o755)
        order = os.path.join(self.tmp, "order.txt")
        with open(order, "w") as f:
            f.write("b*\n")
        with open(os.path.join(self.repo, ".git", "info", "attributes"), "w") as f:
            f.write("* diff=fake\n")
        edited = run_git(self.repo, "rev-parse", "cfg-head:a2.md").strip()
        other = run_git(self.repo, "hash-object", "-w", "--stdin", input=b"replaced\n").strip()
        run_git(self.repo, "replace", edited, other)
        for key, value in (("diff.relative", "true"), ("log.showSignature", "true"), ("gpg.program", tool),
                           ("diff.external", tool), ("diff.fake.textconv", tool), ("diff.fake.command", tool),
                           ("diff.renames", "false"), ("diff.renameLimit", "1"), ("diff.noprefix", "true"),
                           ("diff.mnemonicPrefix", "true"), ("diff.srcPrefix", "SRC/"),
                           ("diff.dstPrefix", "DST/"), ("color.ui", "always"), ("color.diff", "always"),
                           ("core.quotePath", "true"), ("diff.algorithm", "patience"),
                           ("diff.orderFile", order), ("i18n.logOutputEncoding", "ISO-8859-1"),
                           ("core.bigFileThreshold", "1"), ("diff.ignoreSubmodules", "all"),
                           ("core.pager", tool), ("pager.log", tool), ("pager.diff", tool)):
            run_git(self.repo, "config", key, value)

        sub = os.path.join(self.repo, "docs")  # --repo at a subfolder, where diff.relative bites
        plain = lambda *a: subprocess.run(["git", "-C", sub, *a], capture_output=True,
                                          env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                                   GIT_CONFIG_NOSYSTEM="1")).stdout
        # the config is live: plain git shows it and runs the programs
        self.assertEqual(plain("diff", "--name-only", "cfg-base", "cfg-head"), b"")
        self.assertIn(b"\xe9", plain("log", "-1", "--no-show-signature", "--format=%s", "cfg-head"))
        self.assertEqual(plain("cat-file", "blob", edited), b"replaced\n")
        self.assertEqual(plain("diff", "--numstat", "--relative=", "cfg-base", "cfg-head").split(b"\n")[:2],
                         [b"-\t-\tb1.md", b"-\t-\tb2.md"])
        if os.path.exists(marker):
            os.unlink(marker)
        plain("log", "-1", "cfg-head")
        plain("diff", "--relative=", "cfg-base", "cfg-head")
        plain("diff", "--relative=", "--no-ext-diff", "cfg-base", "cfg-head")
        with open(marker) as f:
            ran = f.read()
        self.assertIn("--verify", ran)
        self.assertIn("algo.md", ran)  # the external diff and textconv
        os.unlink(marker)

        state = self.repo_state()
        hostile = build(repo=sub)
        self.assertEqual(state, self.repo_state())
        self.assertFalse(os.path.exists(marker), "the generator ran a configured program")
        for files in (clean, hostile):
            plan = json.loads(files["plan.json"])
            plan.pop("generatedAt")
            files["plan.json"] = plan
        self.assertEqual(hostile, clean)
        self.assertIn("signed café work", hostile["summary.md"].decode())

    def test_cli_heads_branches_file_and_id(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self._cli_checks()
        self.assertIn("site-refresh", out.getvalue())
        self.assertIn("'nope' is not exactly one commit", err.getvalue())

    def _cli_checks(self):
        branches = os.path.join(self.tmp, "branches.txt")
        with open(branches, "w") as f:
            f.write("# heads\nt3/feature https://github.com/o/r/pull/9\n\n")
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--branches", branches,
                                 "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/9")
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head",
                                 "t3/feature=https://github.com/o/r/pull/10", "--plans", self.plans,
                                 "--id", "site-refresh"])
        self.assertEqual(rc, 0)
        plan = self.load(os.path.join(self.plans, "site-refresh"))
        self.assertEqual((plan["id"], plan["title"], plan["review"]["pr"]),
                         ("site-refresh", "Review: t3/feature", "https://github.com/o/r/pull/10"))
        self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--head", "nope",
                                             "--plans", self.plans]), 1)
        self.assertEqual(review_branch.parse_head("a=b=https://x/y"), ("a=b", "https://x/y"))
        self.assertEqual(review_branch.parse_head("weird=name"), ("weird=name", None))

    def test_repo_path_that_is_not_utf8_is_refused(self):
        # git's answer is replaced, because APFS will not create such a folder
        real_run = subprocess.run

        def fake(cmd, **kw):
            proc = real_run(cmd, **kw)
            if "--show-toplevel" in cmd:
                proc.stdout = b"/srv/r\xe9po\n"
            return proc

        with mock.patch.object(review_branch.subprocess, "run", fake), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_non_utf8_names_are_refused(self):
        # a deleted name and a different added name that would both read as "x\ufffd.md"
        self.plumbing_commit("nu-base", [(b"100644", "blob", b"old\n", b"x\xe9.md")])
        self.plumbing_commit("nu-head", [(None, None, None, b"x\xe9.md"),
                                         (b"100644", "blob", b"new\nlines\n", b"x\xe8.md")], parent="nu-base")
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(base="nu-base", head="nu-head")
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "nu-head")))

    def test_partial_clone_is_never_fetched_from(self):
        run_git(self.repo, "config", "uploadpack.allowFilter", "true")
        clone = os.path.join(self.tmp, "partial")
        run_git(self.tmp, "clone", "-q", "--no-local", "--filter=blob:none", "--no-checkout",
                "file://" + self.repo, clone)
        run_git(clone, "branch", "t3/feature", "origin/t3/feature")
        objects = lambda: self.tree(os.path.join(clone, ".git", "objects"))
        state = objects()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=clone, base="origin/main")
        self.assertIn("partial clone", str(cm.exception))
        self.assertIn("fetch", str(cm.exception))
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))
        # a git that ignores GIT_NO_LAZY_FETCH (before 2.45.1) still cannot
        # fetch: GIT_ALLOW_PROTOCOL is set and empty, so no transport is allowed
        env = {k: v for k, v in review_branch.GIT_ENV.items() if k != "GIT_NO_LAZY_FETCH"}
        with mock.patch.object(review_branch, "GIT_ENV", env):
            with self.assertRaises(review_branch.ReviewError):
                self.build(repo=clone, base="origin/main")
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_awkward_filenames(self):
        self.plumbing_commit("odd", [
            (b"100644", "blob", b"# Tab\n\ntext\n", b"tab\there.md")])
        plan_dir = self.build(head="odd")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual(entries["tab\there.md"]["status"], "A")
        self.assertEqual(self.snap(plan_dir, "tab\there.md"), "# Tab\n\ntext\n")
        summary = self.read(plan_dir, "summary.md")
        self.assertRegex(summary, r'(?m)^A \+3 −0 +"tab\\x09here\.md"$')
        self.assertNotIn("\t", summary)
        # names that would land on one file on APFS are refused
        nfc, nfd = "café.md".encode(), "cafe\u0301.md".encode()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tb.md\n" % run_git(
            self.repo, "hash-object", "-w", "--stdin", input=b"two\n").strip()).encode()).strip()
        two = lambda name: (b"100644", "blob", b"two\n", name)
        for first, second in ((nfc, two(nfd)), (nfc, two("CAFÉ.md".encode())),
                              (b"x\xe9.md", two(b"x\xe8.md")),  # not UTF-8: refused
                              (nfc, (b"040000", "tree", inner, "Café.md".encode()))):
            self.plumbing_commit("alias", [(b"100644", "blob", b"one\n", first), second])
            with self.assertRaises(review_branch.ReviewError, msg=repr(second[3])):
                self.build(head="alias")
            self.assertFalse(os.path.exists(os.path.join(self.plans, "alias")))

    def test_gitlink_and_mode_changes_are_listed(self):
        run_git(self.repo, "config", "diff.ignoreSubmodules", "all")
        main_sha = run_git(self.repo, "rev-parse", "main").strip()
        feature_sha = run_git(self.repo, "rev-parse", "t3/feature").strip()
        script = b"#!/bin/sh\necho hi\n"
        self.plumbing_commit("gl-base", [(b"160000", "commit", main_sha, b"sub"),
                                         (b"100644", "blob", script, b"run.sh")])
        self.plumbing_commit("gl-head", [(b"160000", "commit", feature_sha, b"sub"),
                                         (b"100755", "blob", script, b"run.sh")], parent="gl-base")
        plan_dir = self.build(base="gl-base", head="gl-head")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual((entries["sub"]["status"], entries["sub"]["oldMode"], entries["sub"]["newMode"]),
                         ("binary", "160000", "160000"))
        self.assertEqual((entries["run.sh"]["status"], entries["run.sh"]["oldMode"], entries["run.sh"]["newMode"]),
                         ("M", "100644", "100755"))

    def test_binary_blobs_are_not_read(self):
        calls = []
        real = review_branch.blob

        def spy(*args):
            calls.append(args)
            return real(*args)

        with mock.patch.object(review_branch, "blob", spy):
            self.build()
        ids = {run_git(self.repo, "rev-parse", ref + ":img.bin").strip() for ref in ("main", "t3/feature")}
        self.assertTrue(calls)
        for args in calls:
            self.assertFalse(ids & set(args) or "img.bin" in args, args)

    def test_cli_pr_flag(self):
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head", "t3/feature",
                                 "--pr", "https://github.com/o/r/pull/17", "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/17")
        for extra in (["--head", "t3/feature=https://x.test/1", "--pr", "https://x.test/2"],
                      ["--head", "a", "--head", "b", "--pr", "https://x.test/3"],
                      ["--head", "t3/feature", "--title", "Gone"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                review_branch.main(["--repo", self.repo, "--base", "main", "--plans", self.plans] + extra)


    # ─── final fix list (items 1–6) ──────────────────────────────────────────

    def other_repo(self):
        """A second repository with the same branch names and different content."""
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        run_git(other, "init", "-q", "-b", "main")
        for msg, data in (("other base", "other\n"), ("other feature", "other, edited\n")):
            with open(os.path.join(other, "edit.md"), "w") as f:
                f.write(data)
            run_git(other, "add", "-A")
            run_git(other, "commit", "-q", "-m", msg)
            if msg == "other base":
                run_git(other, "checkout", "-q", "-b", "t3/feature")
        return other

    def test_inherited_git_environment_is_ignored(self):
        other = self.other_repo()
        git_dir = os.path.join(other, ".git")
        hostile = {"GIT_DIR": git_dir, "GIT_WORK_TREE": other, "GIT_INDEX_FILE": os.path.join(git_dir, "index"),
                   "GIT_OBJECT_DIRECTORY": os.path.join(git_dir, "objects"), "GIT_COMMON_DIR": git_dir,
                   "GIT_NAMESPACE": "elsewhere", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.relative",
                   "GIT_CONFIG_VALUE_0": "true"}
        mine = run_git(self.repo, "rev-parse", "t3/feature").strip()
        # positive control: plain git in --repo with this environment reads the other repository
        theirs = subprocess.run(["git", "-C", self.repo, "rev-parse", "t3/feature"], capture_output=True,
                                env=dict(os.environ, **hostile)).stdout.decode().strip()
        self.assertNotEqual(theirs, mine)
        with mock.patch.dict(os.environ, hostile):
            plan_dir = self.build()
        plan = self.load(plan_dir)
        self.assertEqual((plan["review"]["headSha"], plan["review"]["repo"]), (mine, self.repo))
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(len(plan["docs"]), 6)

    def test_tracing_never_writes_into_the_repository(self):
        git_dir = os.path.join(self.repo, ".git")
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, "xdg"))
        with open(os.path.join(home, ".gitconfig"), "w") as f:
            f.write("[trace2]\n\tnormalTarget = %s\n\tperfTarget = %s\n\teventTarget = %s\n" % tuple(
                os.path.join(git_dir, n) for n in ("t2-normal.log", "t2-perf.log", "t2-event.log")))
        env = {"HOME": home, "XDG_CONFIG_HOME": os.path.join(home, "xdg"),
               "GIT_TRACE": os.path.join(git_dir, "trace.log"),
               "GIT_TRACE_PERFORMANCE": os.path.join(git_dir, "perf.log")}
        names = lambda: sorted(os.listdir(git_dir))
        before = names()
        # positive control: plain git with this environment and global config writes every log
        subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, check=True,
                       env=dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **env))
        logs = sorted(set(names()) - set(before))
        self.assertEqual(logs, ["perf.log", "t2-event.log", "t2-normal.log", "t2-perf.log", "trace.log"])
        for name in logs:
            os.unlink(os.path.join(git_dir, name))
        with mock.patch.dict(os.environ, env):
            self.build()
        self.assertEqual(names(), before, "the generator wrote a trace log inside .git")

    def test_shallow_or_grafted_history_is_refused(self):
        # a grafts file makes the feature commit a child of main's tip, which
        # moves the merge-base and the before bytes; replace refs are off, grafts are not
        feature = run_git(self.repo, "rev-parse", "t3/feature").strip()
        grafts = os.path.join(self.repo, ".git", "info", "grafts")
        with open(grafts, "w") as f:
            f.write("%s %s\n" % (feature, run_git(self.repo, "rev-parse", "main").strip()))
        plain = subprocess.run(["git", "-C", self.repo, "--no-replace-objects", "merge-base", "main", "t3/feature"],
                               capture_output=True).stdout.decode().strip()
        self.assertEqual(plain, run_git(self.repo, "rev-parse", "main").strip(), "the grafts file is live")
        state = self.tree(os.path.join(self.repo, ".git"))
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("grafts file", str(cm.exception))
        self.assertIn(grafts, str(cm.exception))
        self.assertFalse(os.path.lexists(self.plans))
        self.assertEqual(self.tree(os.path.join(self.repo, ".git")), state)
        os.unlink(grafts)
        # a shallow clone: its history is cut short
        clone = os.path.join(self.tmp, "shallow")
        run_git(self.tmp, "clone", "-q", "--depth", "1", "--no-single-branch", "--no-checkout",
                "file://" + self.repo, clone)
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=clone, base="origin/main", head="origin/t3/feature")
        self.assertIn("shallow repository", str(cm.exception))
        self.assertIn("fetch --unshallow", str(cm.exception))
        self.assertFalse(os.path.lexists(self.plans))

    def test_plans_inside_git_storage_is_refused(self):
        git_dir = os.path.join(self.repo, ".git")
        objects = os.path.join(git_dir, "objects")
        links = {}
        for name, target in (("to-objects", objects), ("to-git", git_dir)):
            links[name] = os.path.join(self.tmp, name)
            os.symlink(target, links[name])
        cases = [links["to-objects"], os.path.join(links["to-objects"], "new", "deeper"), links["to-git"],
                 os.path.join(git_dir, "plans")]
        if os.path.isdir(os.path.join(self.repo, ".GIT")):  # a case-insensitive file system
            cases.append(os.path.join(self.repo, ".GIT", "objects"))
        state = self.tree(git_dir)
        for plans in cases:
            with self.assertRaises(review_branch.ReviewError, msg=plans) as cm:
                self.build(plans=plans)
            self.assertIn("inside the repository's git storage", str(cm.exception))
            self.assertEqual(self.tree(git_dir), state, plans)
        # the work tree outside .git is fine, the usual review-hub/plans
        plan_dir = self.build(plans=os.path.join(self.repo, "review-hub", "plans"))
        self.assertTrue(os.path.isfile(os.path.join(plan_dir, "plan.json")))

    def test_alternates_are_refused_unparsed(self):
        # git clone --shared borrows the source's objects through objects/info/alternates
        shared = os.path.join(self.tmp, "shared")
        run_git(self.tmp, "clone", "-q", "--shared", "--no-checkout", self.repo, shared)
        alternates = os.path.join(shared, ".git", "objects", "info", "alternates")
        self.assertTrue(os.path.getsize(alternates))
        # any content is refused, whatever git would make of it: comments only,
        # a quoted CRLF line, and what --shared wrote
        for content in (b"# nothing but a comment\n", b'"%s"\r\n' % os.fsencode(self.repo), None):
            if content is not None:
                with open(alternates, "wb") as f:
                    f.write(content)
            state = {d: self.tree(d) for d in (os.path.join(shared, ".git"), os.path.join(self.repo, ".git"))}
            with self.assertRaises(review_branch.ReviewError, msg=content) as cm:
                self.build(repo=shared, base="origin/main", head="origin/t3/feature")
            self.assertIn("does not support alternates", str(cm.exception))
            self.assertIn(alternates, str(cm.exception))
            self.assertIn("git clone --no-local", str(cm.exception))
            self.assertFalse(os.path.lexists(self.plans))
            self.assertEqual({d: self.tree(d) for d in state}, state)
        # an empty file borrows nothing, and the clone the message suggests works
        open(os.path.join(self.repo, ".git", "objects", "info", "alternates"), "wb").close()
        self.assertTrue(os.path.isfile(os.path.join(self.build(plan_id="empty"), "plan.json")))
        own = os.path.join(self.tmp, "own")
        run_git(self.tmp, "clone", "-q", "--shared", "--no-checkout", self.repo, shared + "2")
        run_git(self.tmp, "clone", "-q", "--no-local", "--mirror", shared + "2", own)
        self.assertFalse(os.path.lexists(os.path.join(own, "objects", "info", "alternates")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.build(repo=own, base="origin/main", head="origin/t3/feature", plan_id="own"), "plan.json")))

    def test_plan_json_that_appears_during_the_run_is_never_replaced(self):
        plan_dir = os.path.join(self.plans, "t3-feature")
        theirs = b'{"id": "t3-feature", "title": "Hand-written", "docs": []}\n'
        real = review_branch.write_new

        def racing(path, data):
            real(path, data)
            if path.endswith("plan.json.tmp"):
                with open(os.path.join(plan_dir, "plan.json"), "xb") as f:
                    f.write(theirs)

        with mock.patch.object(review_branch, "write_new", racing), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        msg = str(cm.exception)
        tmp = os.path.join(plan_dir, "plan.json.tmp")
        self.assertIn("left untouched", msg)
        self.assertIn(tmp, msg)
        self.assertIn("Use a new --id", msg)
        self.assertNotIn("remove", msg.lower())
        self.assertNotIn("delete", msg.lower())
        self.assertEqual(self.read(plan_dir, "plan.json", "rb"), theirs)
        self.assertEqual(json.loads(self.read(plan_dir, "plan.json.tmp"))["kind"], "review")
        # where hard links fail (outside Windows), the run refuses rather than replace
        if os.name != "nt":
            shutil.rmtree(self.plans)
            with mock.patch("os.link", side_effect=OSError(1, "Operation not permitted")), \
                    self.assertRaises(review_branch.ReviewError) as cm:
                self.build()
            self.assertIn("hard links failed", str(cm.exception))
            self.assertIn(tmp, str(cm.exception))
            self.assertFalse(os.path.lexists(os.path.join(plan_dir, "plan.json")))
            self.assertTrue(os.path.isfile(tmp))

    def test_the_hub_page_of_a_generated_plan_shows_its_summary(self):
        # the before/after entries render in a later change; until then the page shows summary.md
        self.build()
        with mock.patch.dict(loader.CFG, {"plansDir": self.plans, "stateDir": os.path.join(self.tmp, "state")}):
            plans = loader._load_generic(self.plans)
            page = pages.render_plan(plans[0], plans, "")
        self.assertIn("Review summary", page)
        self.assertIn("&quot;t3/feature&quot; at ", page)
        self.assertEqual(page.count("class='spec-section card'"), 1)

    def test_quote_is_one_unambiguous_line(self):
        q = review_branch.quote
        self.assertEqual(q('a"b\\c d'), '"a\\"b\\\\c d"')
        self.assertEqual(q("\t\r\x85\u2028\u2029\x0b\x0c\x1c"), '"\\x09\\x0d\\x85\\u2028\\u2029\\x0b\\x0c\\x1c"')
        self.assertEqual(q("\u00a0\u3000\u200b\u202e\U000e0001"), '"\\xa0\\u3000\\u200b\\u202e\\U000e0001"')
        # a name shows printable ASCII only, as git shows paths by default
        self.assertEqual(q("caf\u00e9 *[x]* `y` ~~~"), '"caf\\xe9 *[x]* `y` ~~~"')
        self.assertEqual(q("a\u034f.txt"), '"a\\u034f.txt"')
        # prose keeps letters and marks, and still escapes what could hide or break a line
        self.assertEqual(q("caf\u00e9\u0301 \u202e\u200b\u00a0\t", prose=True), '"caf\u00e9\u0301 \\u202e\\u200b\\xa0\\x09"')
        # every line separator Python's splitlines() knows (the hub splits on them) is escaped
        seps = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
        for prose in (False, True):
            self.assertEqual(len(q(seps + "x", prose=prose).splitlines()), 1)
        texts = [" a", "a", "a ", "\u00a0a", "\\x20a", '"a', "\\", "\\\\", "a\u200b", "\u202ea", "a\u034f",
                 "\u00e9", "e\u0301", "\u0430", "\u3164a", "a\ufe0f"]
        self.assertEqual(len({q(t) for t in texts}), len(texts), "two different names look the same")
        self.assertTrue(all(" " <= c <= "~" for t in texts for c in q(t)))

    def test_branch_text_in_summary_renders_literally(self):
        names = [b"[l](javascript:alert(1)).md", b"![i](https:x.png).md", b"**b** `c` <i>.md", b"a|b.md",
                 b"```x.md", b"leading.txt", b" leading.txt", b"\xc2\xa0leading.txt", b"\xe2\x80\xaetxt.md",
                 b"a.txt", b"a\xcd\x8f.txt"]  # U+034F COMBINING GRAPHEME JOINER is invisible
        subject = ("[x](javascript:alert(1)) ![i](https://e.test/i.png) **bold** `code` <b>x</b> | \\*lit\\* "
                   "``` ~~~ \u2028- after sep")
        head = "t3/<a>|`c`!"
        sha = self.plumbing_commit(head, [(b"100644", "blob", b"x\n", n) for n in names], msg=subject)
        pr = "https://x.test/p)[y](javascript:alert(1))"
        plan_dir = self.build(head=head, pr=pr, plan_id="hostile")
        summary = self.read(plan_dir, "summary.md")
        self.assertEqual(self.load(plan_dir)["review"]["headSha"], sha)
        page = markdown.md_to_html(summary)
        tags = {t for t in re.findall(r"</?([a-z0-9]+)", page) if not re.fullmatch(r"h[1-6]", t)}
        self.assertEqual(tags, {"p", "pre", "code"}, "only the generator's own markup")
        blocks = [html_text(b).split("\n") for b in re.findall(r"<pre[^>]*><code>(.*?)</code></pre>", page, re.S)]
        self.assertEqual([len(b) for b in blocks], [5, 1, len(names)], "one line per entry, no fence closed early")
        q = review_branch.quote
        self.assertEqual(blocks[0][1], "head         %s at %s" % (q(head), sha[:12]))
        self.assertEqual(blocks[0][4], "pull request %s" % q(pr))
        self.assertEqual(blocks[1], ["%s %s" % (sha[:12], q(subject, prose=True))])
        self.assertIn('\\u2028- after sep"', blocks[1][0], "the whole subject, as written")
        shown = [line[line.index('"'):] for line in blocks[2]]
        self.assertEqual(sorted(shown), sorted(q(n.decode()) for n in names))
        self.assertIn('"\\xa0leading.txt"', shown)
        self.assertIn('"\\u202etxt.md"', shown)
        self.assertIn('"a\\u034f.txt"', shown)
        self.assertEqual(len(set(shown)), len(names), "names that differ look different")

    def test_a_head_is_used_exactly_as_given(self):
        # str.strip() and split() would also remove U+00A0, which a ref name may start with
        nbsp = " t3/feature"
        sha = self.plumbing_commit(nbsp, [(b"100644", "blob", b"other\n", b"other.md")])
        self.assertNotEqual(sha, run_git(self.repo, "rev-parse", "t3/feature").strip())
        branches = os.path.join(self.tmp, "branches.txt")
        with open(branches, "w", encoding="utf-8") as f:
            f.write("# heads\n%s https://x.test/3\n" % nbsp)
        runs = [("a", ["--head", nbsp]), ("b", ["--head", nbsp + "=https://x.test/2"]), ("c", ["--branches", branches])]
        for plan_id, args in runs:
            argv = ["--repo", self.repo, "--base", "main", "--plans", self.plans, "--id", plan_id] + args
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(review_branch.main(argv), 0, err.getvalue())
            review = self.load(os.path.join(self.plans, plan_id))["review"]
            self.assertEqual((review["head"], review["headSha"]), (nbsp, sha), args)
        # a byte-order mark opens the file, not the first ref; U+FEFF + "t3/feature" is another branch
        self.plumbing_commit("﻿t3/feature", [(b"100644", "blob", b"bom\n", b"bom.md")])
        with open(branches, "w", encoding="utf-8-sig", newline="") as f:
            f.write("t3/feature\r\n")
        self.assertEqual(review_branch.read_branches(branches), [("t3/feature", None)])

    def test_an_ambiguous_ref_is_refused(self):
        # a tag and a branch both named t3/feature: git would pick the tag and only warn
        tag_sha = run_git(self.repo, "rev-parse", "main").strip()
        run_git(self.repo, "update-ref", "refs/tags/t3/feature", tag_sha)
        run_git(self.repo, "config", "core.warnAmbiguousRefs", "false")  # cannot switch the check off
        for kw in ({"head": "t3/feature"}, {"head": "refs/heads/t3/feature", "base": "t3/feature"}):
            with self.assertRaises(review_branch.ReviewError, msg=kw) as cm:
                self.build(plan_id="amb", **kw)
            self.assertIn("ambiguous", str(cm.exception))
            self.assertIn("refs/heads/<name>", str(cm.exception))
            self.assertFalse(os.path.lexists(self.plans))
        plan_dir = self.build(head="refs/heads/t3/feature", plan_id="full")
        self.assertEqual(self.load(plan_dir)["review"]["headSha"],
                         run_git(self.repo, "rev-parse", "refs/heads/t3/feature").strip())

    def test_hub_fields_show_names_escaped(self):
        # title, tagline and branch are HTML text in the hub: a look-alike ref must not match another
        head = "t3/feature͏"
        self.plumbing_commit(head, [(b"100644", "blob", b"x\n", b"x.md")])
        plan = self.load(self.build(head=head, plan_id="lookalike"))
        self.assertEqual(plan["title"], "Review: t3/feature\\u034f")
        self.assertEqual(plan["branch"], "t3/feature\\u034f")
        self.assertIn("t3/feature\\u034f against main.", plan["tagline"])
        self.assertEqual(plan["review"]["head"], head, "the exact ref is kept")
        self.assertEqual(review_branch.label(":/a  b"), ":/a\\x20\\x20b")
        self.assertNotEqual(review_branch.label("a\\x20"), review_branch.label("a "))


def html_text(page):
    """page with its tags removed and entities decoded."""
    import html
    return html.unescape(re.sub(r"<[^>]+>", "", page))


if __name__ == "__main__":
    unittest.main()
