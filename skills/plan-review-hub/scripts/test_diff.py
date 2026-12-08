#!/usr/bin/env python3
"""Tests for the review diff engine, prh/diff.py: markdown blocks, alignment,
word diffs, code diffs and the fallback.

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_diff.py
"""

import copy
import difflib
import json
import os
import random
import re
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import diff  # noqa: E402

PERF_BUDGET_MS = 150   # plan 04 budget for a 1,000-line resume diff on 3.9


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



def rewritten_runs(runs, size, heading, words_per_line=(10, 16)):
    """runs changed runs of size similar lines (long, so pairing them is
    costly), each run after an unchanged heading line."""
    rng = random.Random(4)
    words = "the a of to and in plan hub page server note save branch change test budget render".split()
    before, after = [], []
    for r in range(runs):
        before.append(heading % r)
        after.append(heading % r)
        for _ in range(size):
            line = " ".join(rng.choice(words) for _ in range(rng.randint(*words_per_line)))
            before.append("- %s.\n" % line)
            after.append("- %s, edited.\n" % line.replace(" the ", " a "))
    return "".join(before), "".join(after)


class MeterTests(unittest.TestCase):
    """The meter bounds a whole file's matching work: once pairing has spent it,
    the blocks or lines left stay plain deletes and inserts; when line matching
    would spend it, the file falls back to the plain unified diff."""

    def test_a_spent_meter_leaves_later_code_runs_unpaired(self):
        # 50 runs of 50 removed x 50 added lines: each run is under the per-run
        # pair cap, but scoring all of them took 24 s
        a, b = rewritten_runs(50, 50, "def section_%d():\n")
        t0 = time.perf_counter()
        r = diff.code_diff(a, b)
        self.assertLess((time.perf_counter() - t0) * 1000, 1500)
        self.assertFalse(r["too_large"])
        removed = [l for h in r["hunks"] for l in h["lines"] if l["tag"] == "-"]
        self.assertEqual(len(removed), 2500)
        self.assertIsNotNone(removed[0]["words"])
        self.assertIsNone(removed[-1]["words"])

    def test_a_spent_meter_leaves_later_markdown_regions_unpaired(self):
        # 24 regions of 100 edited bullets each: under the per-region cap, 2 s to pair
        a, b = rewritten_runs(24, 100, "## Section %d\n")
        t0 = time.perf_counter()
        r = diff.diff_markdown(a, b)
        self.assertLess((time.perf_counter() - t0) * 1000, 1500)
        self.assertFalse(r["too_large"])
        kinds = [o["op"] for o in r["ops"] if o["op"] != "equal"]
        self.assertEqual(kinds[:100], ["replace"] * 100)
        self.assertEqual(set(kinds[-200:]), {"delete", "insert"})

    def test_a_spent_meter_stops_pairing_inside_one_region(self):
        # one region of 60 x 60 long bullets: 2.5 s to score every pair
        a, b = rewritten_runs(1, 60, "## Section %d\n", (100, 120))
        t0 = time.perf_counter()
        r = diff.diff_markdown(a, b)
        self.assertLess((time.perf_counter() - t0) * 1000, 1500)
        kinds = [o["op"] for o in r["ops"] if o["op"] != "equal"]
        self.assertEqual(kinds[0], "replace")
        self.assertLess(kinds.count("replace"), 60)
        self.assertEqual(kinds.count("delete"), kinds.count("insert"))
        self.assertGreater(kinds.count("delete"), 0)

    def test_fewer_regions_still_pair(self):
        a, b = rewritten_runs(6, 40, "## Section %d\n")
        self.assertEqual([o["op"] for o in diff.diff_markdown(a, b)["ops"]].count("replace"), 240)
        a, b = rewritten_runs(3, 10, "def section_%d():\n")
        removed = [l for h in diff.code_diff(a, b)["hunks"] for l in h["lines"] if l["tag"] == "-"]
        self.assertTrue(all(l["words"] is not None for l in removed))

    def test_a_line_search_is_charged_for_every_line_it_scans(self):
        # 3 per before line scanned, 4 per after-side occurrence: a line absent
        # from the after side still costs a lookup
        meter = diff._Meter(1000)
        diff._MeteredMatcher(["x\n", "gone\n", "y\n"], ["y\n", "y\n", "x\n"], meter).find_longest_match(0, 3, 0, 3)
        self.assertEqual(1000 - meter.left, 3 * 3 + 4 * 3)

    def test_a_fence_whose_line_matching_spends_the_meter_falls_back(self):
        # the file's line matching and the fence's share one meter: a fence that
        # cannot be matched would show no lines, so the file falls back instead
        body = ["l%d\n" % (i % 50) for i in range(1000)]
        edited = [("x\n" if i % 10 == 0 else line) for i, line in enumerate(body)]
        before, after = "```\n" + "".join(body) + "```\n", "```\n" + "".join(edited) + "```\n"
        spent = diff._Meter(10 ** 12)
        diff._line_opcodes(diff._lines(before), diff._lines(after), diff.MAX_CHANGED_LINES, spent)
        once = 10 ** 12 - spent.left
        with mock.patch.object(diff, "_MAX_WORK", once * 3 // 2):
            r = diff.diff_markdown(before, after)
            self.assertTrue(r["too_large"])
            self.assertTrue(r["unified"].startswith("--- before\n+++ after\n@@ -1,5 +1,5 @@\n ```\n-l0\n+x\n"))
        with mock.patch.object(diff, "_MAX_WORK", once * 3):
            self.assertEqual([o["op"] for o in diff.diff_markdown(before, after)["ops"]], ["replace"])

    def test_align_alone_is_not_bounded(self):
        ba, bb = (diff.parse_blocks(t) for t in rewritten_runs(1, 3, "## Section %d\n"))
        self.assertEqual([o["op"] for o in diff.align(ba, bb)], ["equal"] + ["replace"] * 3)
        self.assertNotIn("replace", [o["op"] for o in diff.align(ba, bb, diff._Meter(0))])


class MovedAndEditedTests(unittest.TestCase):
    """The finding left open in #15: a block that moved and changed only in what
    its words do not see (a line ending, a blank line, spacing) was a move with
    score 1.0 and no diff, so the edit was lost. 1.0 is now for exact keys only."""

    def ops(self, before, after):
        return [(o["op"], o.get("score"), "code" in o, "words" in o)
                for o in diff.diff_markdown(before, after)["ops"] if o["op"] != "equal"]

    def test_a_moved_fence_with_an_edited_blank_line_carries_its_code_diff(self):
        before = "# A\n\nIntro one here.\n\n```sh\nmake build\n\nmake test\n```\n\n# B\n\nOther words.\n"
        after = "# A\n\nIntro one here.\n\n# B\n\nOther words.\n\n```sh\nmake build\nmake test\n```\n"
        [(op, score, code, words)] = self.ops(before, after)
        self.assertEqual((op, code, words), ("move", True, False))
        self.assertLess(score, 1.0)
        res = diff.diff_markdown(before, after)
        rows = [l for o in res["ops"] if "code" in o for h in o["code"]["hunks"] for l in h["lines"]]
        self.assertEqual([(l["tag"], l["text"]) for l in rows if l["tag"] != " "], [("-", "")])

    def test_a_moved_fence_with_an_edited_line_ending_carries_its_code_diff(self):
        before = "Para one.\n\n```\r\nx = 1\r\ny = 2\r\n```\n\n# H\n"
        after = "Para one.\n\n# H\n\n```\r\nx = 1\ny = 2\r\n```\n"
        [(op, score, code, _)] = self.ops(before, after)
        self.assertEqual((op, code), ("move", True))
        self.assertLess(score, 1.0)

    def test_a_moved_paragraph_with_edited_spacing_carries_its_word_diff(self):
        [(op, score, _, words)] = self.ops("Top a , b here.\n\n# H\n", "# H\n\nTop a, b here.\n")
        self.assertEqual((op, words), ("move", True))
        self.assertLess(score, 1.0)

    def test_an_edited_frontmatter_scores_below_one(self):
        [(op, score, code, _)] = self.ops("---\ntitle: x\r\n---\n# T\n", "---\ntitle: x\n---\n# T\n")
        self.assertEqual((op, code), ("replace", True))
        self.assertLess(score, 1.0)

    def test_an_exact_move_keeps_score_one_and_no_diff(self):
        fence = "```sh\nmake build\n\nmake test\n```"
        before = "# A\n\nIntro one here.\n\n%s\n\n# B\n\nOther words.\n" % fence
        after = "# A\n\nIntro one here.\n\n# B\n\nOther words.\n\n%s\n" % fence
        self.assertEqual(self.ops(before, after), [("move", 1.0, False, False)])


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


if __name__ == "__main__":
    unittest.main()
